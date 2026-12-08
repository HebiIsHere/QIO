/**
 * 卡片引用「本机已确认事实」的纯逻辑（R29 契约 §3.3）。
 *
 * 为什么单独一个叶子模块：同一条引用可能在**两个页面**上被改绑 / 移除 ——
 * 星球页（管理区 → 讨论记录 → 引用面板）和聊天（MessageStream → 引用面板）。
 * 界面要立刻一致，靠的是同一份事实：
 *
 * - `stores/session.ts` 拥有这份事实（`removedCardRefIds` / `rebasedCardRefs`），
 *   聊天渲染与历史分页落地都按它校正；
 * - `planet/manageViews.ts` 的分页合并也按它校正迟到的讨论记录分页；
 * - 聊天 / 管理区两个事件处理路径用 `cardRefFromReceipt` 解析同一份回执字段。
 *
 * 这里只有纯函数：不依赖 store、不发请求、不碰 DOM，任一方向都不会形成循环依赖。
 */

/** 一条引用的轻量摘要（与 store 的 MessageCardRef / 服务端的 CardReferenceSummary 同形）。 */
export interface CardRefFact {
  refId: string;
  archiveId: string;
  cardId: string;
  version: number;
  title: string;
  kind: string;
  availability: "readable" | "retryable" | "cleaned";
}

/**
 * 本机已确认的引用事实（按 refId）。
 *
 * - `removedCardRefIds`：已在服务端 detach 成功的引用；
 * - `rebasedCardRefs`：已改绑成功、按服务端回执替换的摘要。
 */
export interface CardRefFacts {
  removedCardRefIds: string[];
  rebasedCardRefs: Record<string, CardRefFact>;
}

/** 事实保留上限（有界，避免会话内无限增长）：只用于挡住迟到的历史读取，刷新后服务端已是新事实。 */
export const MAX_CARD_REF_FACTS = 500;

const AVAILABILITIES = new Set(["readable", "retryable", "cleaned"]);

/**
 * 回执 / 摘要 → 归一化的引用事实。
 *
 * refId 以调用方给的为准（缺了才退回摘要里的）：改绑回执里的 `reference` 理论上
 * 带同一个 id，但不拿它当唯一来源 —— 实时事件与历史摘要的写法并不完全一致。
 */
export function normalizeCardRef(
  refId: string,
  reference: Partial<CardRefFact> | null | undefined,
): CardRefFact | null {
  if (!reference) return null;
  const id = String(refId || reference.refId || "").trim();
  if (!id) return null;
  const availability = AVAILABILITIES.has(String(reference.availability))
    ? (reference.availability as CardRefFact["availability"])
    : "retryable";
  return {
    refId: id,
    archiveId: String(reference.archiveId || ""),
    cardId: String(reference.cardId || ""),
    version: Math.trunc(Number(reference.version) || 0),
    title: String(reference.title || ""),
    kind: String(reference.kind || "text"),
    availability,
  };
}

/**
 * 改绑成功回执 → 引用事实（聊天与管理区共用的同一套字段处理）。
 *
 * 回执里的 refId 是**这条关联**的 id（不是归档 id、不是卡片 id）；缺省时退回摘要自带的那条，
 * 两者都没有就返回 null，调用方据此什么都不改（不构造幽灵引用）。
 */
export function cardRefFromReceipt(
  payloadRefId: string | null | undefined,
  reference: Partial<CardRefFact> | null | undefined,
): CardRefFact | null {
  const refId = String(payloadRefId || "").trim();
  if (!refId && !reference?.refId) return null;
  return normalizeCardRef(refId, reference);
}

/** 引用面板上报的改绑回执（`@rebound` 的 payload）。 */
export interface CardRefRebindReceipt {
  refId?: string;
  previousArchiveId?: string;
  reference?: Partial<CardRefFact> | null;
}

/**
 * 改绑回执 → 「用哪个 refId 定位 + 更新成什么」。
 *
 * 聊天（MessageStream）和星球页（ManagementArea）都从引用面板收到同一种 payload，
 * 这里只做一次字段处理，两边都调它 —— 不允许各自再写一份映射。
 * 回执缺 refId / 缺摘要时返回 null：调用方据此什么都不改。
 */
export function cardRefRebaseOf(
  receipt: CardRefRebindReceipt | null | undefined,
): { refId: string; reference: CardRefFact } | null {
  const reference = receipt?.reference;
  if (!reference) return null;
  const refId = String(receipt?.refId || reference.refId || "").trim();
  if (!refId) return null;
  const normalized = normalizeCardRef(refId, reference);
  if (!normalized) return null;
  return { refId, reference: normalized };
}

/** 记下一条已移除的引用（同一 id 只记一次，超上限丢最早的）。 */
export function withRemovedCardRef(facts: CardRefFacts, refId: string): CardRefFacts {
  const id = String(refId || "").trim();
  if (!id) return facts;
  const removedCardRefIds = facts.removedCardRefIds.includes(id)
    ? facts.removedCardRefIds
    : [...facts.removedCardRefIds, id].slice(-MAX_CARD_REF_FACTS);
  if (!facts.rebasedCardRefs[id]) return { removedCardRefIds, rebasedCardRefs: facts.rebasedCardRefs };
  const rebasedCardRefs = { ...facts.rebasedCardRefs };
  delete rebasedCardRefs[id];
  return { removedCardRefIds, rebasedCardRefs };
}

/** 记下一条改绑后的引用（已移除的 id 不再接受改绑：移除是终态）。 */
export function withRebasedCardRef(
  facts: CardRefFacts,
  refId: string,
  reference: Partial<CardRefFact> | null | undefined,
): { facts: CardRefFacts; reference: CardRefFact | null } {
  const id = String(refId || "").trim();
  if (!id) return { facts, reference: null };
  if (facts.removedCardRefIds.includes(id)) return { facts, reference: null };
  const normalized = normalizeCardRef(id, reference);
  if (!normalized) return { facts, reference: null };
  const rebasedCardRefs = { ...facts.rebasedCardRefs, [id]: normalized };
  const keys = Object.keys(rebasedCardRefs);
  if (keys.length > MAX_CARD_REF_FACTS) delete rebasedCardRefs[keys[0]];
  return { facts: { removedCardRefIds: facts.removedCardRefIds, rebasedCardRefs }, reference: normalized };
}

/**
 * 用本机事实校正一份引用列表（**返回新数组，不改入参**）。按下面的顺序逐条处理：
 *
 * 1. 已移除的 refId 丢弃：迟到的历史分页不许把胶囊带回来；
 * 2. 没有改绑事实的保留服务端返回的条目；
 * 3. 事实与分页指向的归档相同（`archiveId` 相等）时保留服务端条目：分页已经反映
 *    改绑结果，它比回执更新 —— 副本后来被清理（`cleaned`）、重试（`retryable`）、
 *    或恢复可读（`readable`），都采用这一次的服务端状态；
 * 4. 分页仍返回改绑前的归档时按回执校正：迟到的旧分页不许把标签退回旧版。
 *
 * 归档身份只认 `archiveId`：用户可以改绑到**更早**的版本，`version` 的大小不能表示
 * 回执先后。回执本身没带归档 id 时无法比对身份，按第 4 条处理（沿用旧行为）。
 *
 * 没有任何事实时原样返回同一个数组（既省一次分配，也让调用方能判断「没改动」）。
 */
export function applyCardRefFacts<T extends CardRefFact>(refs: T[], facts: CardRefFacts): T[] {
  if (!refs.length) return refs;
  if (!facts.removedCardRefIds.length && Object.keys(facts.rebasedCardRefs).length === 0) {
    return refs;
  }
  const out: T[] = [];
  for (const ref of refs) {
    if (facts.removedCardRefIds.includes(ref.refId)) continue;
    const rebased = facts.rebasedCardRefs[ref.refId];
    // 分页已指向改绑目标：服务端这份更新（可用性可能已变），不再用旧回执覆盖它。
    if (rebased && rebased.archiveId && rebased.archiveId === ref.archiveId) {
      out.push(ref);
      continue;
    }
    // 事实与 T 同形（改绑只换摘要字段）：保留 T 的形态，不改任何其它字段。
    out.push(rebased ? { ...ref, ...rebased } : ref);
  }
  return out;
}
