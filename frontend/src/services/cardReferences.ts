/**
 * 卡片引用（R29 公共契约 §3.3）的前端接口。
 *
 * 边界（必须守住）：
 * - **只复用 `services/api.ts` 的 `request`**：鉴权头、后端地址解析、超时、401/403 重置
 *   都在那一处；这里不新建第二套请求栈、不自带 fetch 包装。
 * - 消息里只带**轻量摘要**（refId / archiveId / cardId / version / title / kind /
 *   availability）；正文、材料与存储路径只在详情接口里按需读取（契约 §3.3 最后一条）。
 * - 后端字段是 snake_case（`ref_id`）还是契约里的 camelCase（`refId`）都能读：
 *   归一化只做「有就取、没有就不编」，缺字段的消息不会凭空出现一条引用。
 */
import { API_TIMEOUT_MS, request } from "./api";

/* ---------------------------------------------------------------------------
 * 类型
 * ------------------------------------------------------------------------- */

/**
 * 历史副本的可用性（契约 §3.2 / §3.3）：
 * - `readable`：文字正文或托管副本真的还在，可以阅读；
 * - `retryable`：临时读不到（权限 / 忙碌 / 路径暂不可用），可以重试，**不是**已清理；
 * - `cleaned`：已按既有清理规则清除，只剩历史标题，预览与下载都必须禁用。
 */
export type CardReferenceAvailability = "readable" | "retryable" | "cleaned";

/** 消息身上携带的引用摘要（契约 §3.3）。 */
export interface CardReferenceSummary {
  refId: string;
  archiveId: string;
  cardId: string;
  /** 引用时固定的归档版本（第 N 版）；拿不到就是 0，不猜成当前版。 */
  version: number;
  title: string;
  /** 卡片种类：text / file / code / url / reply（后端给什么用什么）。 */
  kind: string;
  availability: CardReferenceAvailability;
}

/** 引用来源消息的摘要：只够在列表里认出「是哪一句」，不带正文全文以外的路径。 */
export interface CardReferenceMessageSummary {
  id: string;
  role: string;
  /** 列表里显示的摘录（后端给 excerpt 时优先用 excerpt）。 */
  content: string;
  createdAt: string;
  topicId: string;
  fragmentId: string;
  /** 这条消息属于哪块板面（点开原板对话时用；没有就是空串）。 */
  boardId: string;
}

/** 一张卡片的相关对话里的一行。 */
export interface CardReferenceRow extends CardReferenceSummary {
  messageId: string;
  boardId: string;
  topicId: string;
  createdAt: string;
  excerpt: string;
  message: CardReferenceMessageSummary | null;
}

/** 卡片当前状态 + 这一页引用（契约 §3.3 的 `/references` 响应）。 */
export interface CardReferenceList {
  cardId: string;
  card: {
    exists: boolean;
    /** 卡片已删除时也可能给出历史标题；没有就是空串。 */
    title: string;
    /** 当前版本；卡片已删除 / 没读到就是 null（不编造）。 */
    currentVersion: number | null;
  };
  references: CardReferenceRow[];
  total: number;
  offset: number;
  limit: number;
}

/** 归档文件（历史副本）的轻量事实；不含字节与存储路径。 */
export interface CardReferenceFileFacts {
  available: boolean;
  name: string;
  size: number | null;
  /** 托管副本的附件 id：有它就走既有附件预览 / 下载链路。 */
  attachmentId: string;
  /** 后端直接给下载地址时用它（没有附件 id 的旧数据）。 */
  downloadUrl: string;
}

/** `GET /api/interactive/card-references/{ref_id}` 的详情。 */
export interface CardReferenceDetail extends CardReferenceSummary {
  boardId: string;
  topicId: string;
  /** 当时归档的正文（文字卡 / 代码卡）；文件卡通常为空。 */
  content: string;
  meta: Record<string, unknown>;
  material: Record<string, unknown>;
  file: CardReferenceFileFacts;
  archivedAt: string;
  /** 卡片现在的版本：比 version 大就是「卡片已改到下一版，这里展示的是当时那一版」。 */
  currentVersion: number | null;
  /** 卡片是否还在板上（删卡后历史仍可读，只是不能再定位）。 */
  cardExists: boolean;
  message: CardReferenceMessageSummary | null;
}

/** 可改绑的历史归档（只读入口）：不含存储路径，只给版本 / 可用性等事实。 */
export interface CardArchiveOption {
  archiveId: string;
  cardId: string;
  version: number;
  title: string;
  kind: string;
  availability: CardReferenceAvailability;
  /** cleaned 只剩历史标题：可以看见，但不能作为改绑目标。 */
  selectable: boolean;
  archivedAt: string;
  availabilityReason: string;
}

/** `GET /api/interactive/boards/{board}/cards/{card}/archives` 的响应。 */
export interface CardArchiveList {
  boardId: string;
  cardId: string;
  topicId: string;
  card: {
    exists: boolean;
    title: string;
    currentVersion: number | null;
  };
  archives: CardArchiveOption[];
  total: number;
}

/** `POST /api/interactive/card-references/{ref}/rebind` 的回执。 */
export interface CardReferenceRebindResult {
  ok: boolean;
  /** 真的改了这一条关联。 */
  changed: boolean;
  /** 同一条消息已经引用了目标版本：没有重复写入（此时 refId 可能是既有那条）。 */
  deduped: boolean;
  refId: string;
  requestedRefId: string;
  messageId: string;
  previousArchiveId: string;
  archiveId: string;
  /** 改绑后的轻量摘要（服务端回执，不是前端推断）。 */
  reference: CardReferenceSummary | null;
  /** 改绑后的完整详情（正文 / 材料 / 文件事实 / 来源消息）。 */
  detail: CardReferenceDetail | null;
}

/** 片段消息（`/api/fragments/{id}/messages`）里的一条，带可选引用摘要。 */
export interface FragmentMessagePageItem {
  id: string;
  role: string;
  content: string;
  content_type: string;
  created_at: string;
  cardRefs: CardReferenceSummary[];
}

export interface FragmentMessagePage {
  fragment_id: string;
  topic_id: string;
  total: number;
  offset: number;
  limit: number;
  messages: FragmentMessagePageItem[];
}

export interface FragmentMessagesQuery {
  offset?: number;
  limit?: number;
  /**
   * 只列「引用过这张卡」的记录（契约 §3.3）。
   * 分页在 SQL 里做：传了它就是**真实整话题**的分页，不是筛当前缓存页。
   */
  cardId?: string | null;
}

/* ---------------------------------------------------------------------------
 * 归一化（snake_case / camelCase 都读；缺字段不编造）
 * ------------------------------------------------------------------------- */

type JsonRecord = Record<string, unknown>;

function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pick(record: JsonRecord, ...keys: string[]): unknown {
  for (const key of keys) {
    const value = record[key];
    if (value !== undefined && value !== null) return value;
  }
  return undefined;
}

function textOf(value: unknown): string {
  return typeof value === "string" ? value : value === undefined || value === null ? "" : String(value);
}

function numberOf(value: unknown): number {
  const numeric = typeof value === "number" ? value : Number(value);
  return Number.isFinite(numeric) ? numeric : 0;
}

function versionOf(value: unknown): number {
  const numeric = Math.trunc(numberOf(value));
  return numeric > 0 ? numeric : 0;
}

const AVAILABILITIES: ReadonlySet<string> = new Set(["readable", "retryable", "cleaned"]);

/**
 * 未知 / 缺省一律按 `retryable`：临时读不到可以重试，**不谎报已清理**
 * （契约 §3.2 的诚实口径：只有真的清除了才是 cleaned）。
 */
export function availabilityOf(value: unknown): CardReferenceAvailability {
  const text = textOf(value).trim().toLowerCase();
  return (AVAILABILITIES.has(text) ? text : "retryable") as CardReferenceAvailability;
}

/** 一条引用摘要；连 refId 都没有时返回 null（不构造幽灵引用）。 */
export function normalizeCardReference(raw: unknown): CardReferenceSummary | null {
  if (!isRecord(raw)) return null;
  const refId = textOf(pick(raw, "refId", "ref_id", "id")).trim();
  if (!refId) return null;
  return {
    refId,
    archiveId: textOf(pick(raw, "archiveId", "archive_id")),
    cardId: textOf(pick(raw, "cardId", "card_id")),
    version: versionOf(pick(raw, "version", "content_version")),
    title: textOf(pick(raw, "title", "card_title", "name")),
    kind: textOf(pick(raw, "kind", "card_kind")),
    availability: availabilityOf(pick(raw, "availability", "state")),
  };
}

/** 消息上的 `cardRefs`：接受数组 / 单条 / 缺省；坏条目逐条跳过。 */
export function normalizeCardRefs(raw: unknown): CardReferenceSummary[] {
  if (!Array.isArray(raw)) return [];
  const out: CardReferenceSummary[] = [];
  for (const item of raw) {
    const normalized = normalizeCardReference(item);
    if (normalized) out.push(normalized);
  }
  return out;
}

/** 胶囊文案（契约 §3.3 的「卡名 · 第 N 版」）：版本未知时不写「第 0 版」。 */
export function cardReferenceChipLabel(reference: Pick<CardReferenceSummary, "title" | "version">): string {
  const title = String(reference.title || "").trim() || "未命名卡片";
  const version = Math.trunc(Number(reference.version) || 0);
  return version > 0 ? `${title} · 第 ${version} 版` : title;
}

function normalizeMessageSummary(raw: unknown): CardReferenceMessageSummary | null {
  if (!isRecord(raw)) return null;
  const id = textOf(pick(raw, "id", "message_id", "messageId")).trim();
  if (!id) return null;
  return {
    id,
    role: textOf(pick(raw, "role")),
    content: textOf(pick(raw, "content", "excerpt")),
    createdAt: textOf(pick(raw, "created_at", "createdAt")),
    topicId: textOf(pick(raw, "topic_id", "topicId")),
    fragmentId: textOf(pick(raw, "fragment_id", "fragmentId")),
    boardId: textOf(pick(raw, "board_id", "boardId")),
  };
}

function normalizeRow(raw: unknown): CardReferenceRow | null {
  const summary = normalizeCardReference(raw);
  if (!summary || !isRecord(raw)) return null;
  const message = normalizeMessageSummary(pick(raw, "message", "source_message", "sourceMessage"));
  const createdAt = textOf(pick(raw, "createdAt", "created_at", "archived_at"));
  const excerpt = textOf(pick(raw, "excerpt", "snippet", "message_excerpt"));
  return {
    ...summary,
    messageId: textOf(pick(raw, "messageId", "message_id")) || message?.id || "",
    boardId: textOf(pick(raw, "boardId", "board_id")) || message?.boardId || "",
    topicId: textOf(pick(raw, "topicId", "topic_id")) || message?.topicId || "",
    createdAt,
    excerpt: excerpt || message?.content?.slice(0, 120) || "",
    message,
  };
}

function normalizeFileFacts(raw: unknown): CardReferenceFileFacts {
  if (!isRecord(raw)) {
    return { available: false, name: "", size: null, attachmentId: "", downloadUrl: "" };
  }
  const attachmentId = textOf(pick(raw, "attachmentId", "attachment_id", "id")).trim();
  const size = numberOf(pick(raw, "size", "size_bytes"));
  const availableRaw = pick(raw, "available", "present");
  return {
    // 后端没写 available 但有附件 id / 下载地址：按「可用」处理（不能反过来把能下载的说成已清理）。
    available: availableRaw === undefined ? Boolean(attachmentId) : availableRaw === true,
    name: textOf(pick(raw, "name", "file_name", "title")),
    size: size > 0 ? size : null,
    attachmentId,
    downloadUrl: textOf(pick(raw, "downloadUrl", "download_url", "url")),
  };
}

/* ---------------------------------------------------------------------------
 * 接口
 * ------------------------------------------------------------------------- */

/**
 * 一张卡片的相关对话（分页在服务端，契约 §3.3）。
 *
 * boardId / cardId 都是**真实 id**（不是索引、不是标题）：卡片删除后仍可查历史，
 * 返回里的 `card.exists === false` 用来隐藏失效的「在互动板中查看」。
 */
export async function fetchCardReferences(
  boardId: string,
  cardId: string,
  offset = 0,
  limit = 20,
): Promise<CardReferenceList> {
  const board = String(boardId || "").trim();
  const card = String(cardId || "").trim();
  if (!board || !card) {
    return {
      cardId: card,
      card: { exists: false, title: "", currentVersion: null },
      references: [],
      total: 0,
      offset,
      limit,
    };
  }
  const safeOffset = Math.max(0, Math.trunc(Number(offset) || 0));
  const safeLimit = Math.min(100, Math.max(1, Math.trunc(Number(limit) || 20)));
  const data = await request<JsonRecord>(
    `/api/interactive/boards/${encodeURIComponent(board)}/cards/${encodeURIComponent(card)}` +
      `/references?offset=${safeOffset}&limit=${safeLimit}`,
    { timeoutMs: API_TIMEOUT_MS.bulk },
  );
  const cardFacts = isRecord(pick(data, "card")) ? (pick(data, "card") as JsonRecord) : {};
  const listRaw = pick(data, "references", "items");
  const references: CardReferenceRow[] = [];
  if (Array.isArray(listRaw)) {
    for (const item of listRaw) {
      const row = normalizeRow(item);
      if (row) references.push(row);
    }
  }
  const currentVersion = versionOf(pick(cardFacts, "currentVersion", "current_version"));
  return {
    cardId: textOf(pick(data, "cardId", "card_id")) || card,
    card: {
      exists: pick(cardFacts, "exists") === true,
      title: textOf(pick(cardFacts, "title")),
      currentVersion: currentVersion > 0 ? currentVersion : null,
    },
    references,
    total: numberOf(pick(data, "total")) || references.length,
    offset: numberOf(pick(data, "offset")) || safeOffset,
    limit: numberOf(pick(data, "limit")) || safeLimit,
  };
}

/** 引用详情响应 → 前端形状（详情接口与改绑回执共用同一份归一化）。 */
function normalizeDetail(data: JsonRecord, fallbackId: string): CardReferenceDetail {
  const summary = normalizeCardReference({ ...data, refId: pick(data, "refId", "ref_id") ?? fallbackId });
  const currentVersion = versionOf(pick(data, "currentVersion", "current_version"));
  const cardFacts = isRecord(pick(data, "card")) ? (pick(data, "card") as JsonRecord) : {};
  return {
    refId: summary?.refId ?? fallbackId,
    archiveId: summary?.archiveId ?? "",
    cardId: summary?.cardId ?? "",
    version: summary?.version ?? 0,
    title: summary?.title ?? "",
    kind: summary?.kind ?? "",
    availability: summary?.availability ?? availabilityOf(pick(data, "availability")),
    boardId: textOf(pick(data, "boardId", "board_id")),
    topicId: textOf(pick(data, "topicId", "topic_id")),
    content: textOf(pick(data, "content")),
    meta: isRecord(pick(data, "meta", "meta_json")) ? (pick(data, "meta", "meta_json") as JsonRecord) : {},
    material: isRecord(pick(data, "material", "material_json"))
      ? (pick(data, "material", "material_json") as JsonRecord)
      : {},
    file: normalizeFileFacts(pick(data, "file")),
    archivedAt: textOf(pick(data, "archivedAt", "archived_at")),
    currentVersion: currentVersion > 0 ? currentVersion : null,
    cardExists:
      pick(data, "cardExists", "card_exists") === true ||
      pick(cardFacts, "exists") === true,
    message: normalizeMessageSummary(pick(data, "message", "source_message", "sourceMessage")),
  };
}

/** 一条引用的详情（正文 / 材料 / 文件事实 / 来源消息摘要 / availability）。 */
export async function fetchCardReferenceDetail(refId: string): Promise<CardReferenceDetail> {
  const id = String(refId || "").trim();
  if (!id) throw new Error("缺少引用 id，无法读取这次引用");
  const data = await request<JsonRecord>(
    `/api/interactive/card-references/${encodeURIComponent(id)}`,
    { timeoutMs: API_TIMEOUT_MS.bulk },
  );
  return normalizeDetail(data, id);
}

function normalizeArchiveOption(raw: unknown): CardArchiveOption | null {
  if (!isRecord(raw)) return null;
  const archiveId = textOf(pick(raw, "archiveId", "archive_id", "id")).trim();
  if (!archiveId) return null;
  const availability = availabilityOf(pick(raw, "availability"));
  const selectableRaw = pick(raw, "selectable");
  return {
    archiveId,
    cardId: textOf(pick(raw, "cardId", "card_id")),
    version: versionOf(pick(raw, "version", "content_version")),
    title: textOf(pick(raw, "title")),
    kind: textOf(pick(raw, "kind")),
    availability,
    // 后端没给 selectable 时按可用性推断；cleaned 一律不可选（不伪造「可改绑」）。
    selectable:
      selectableRaw === undefined
        ? availability !== "cleaned"
        : selectableRaw === true && availability !== "cleaned",
    archivedAt: textOf(pick(raw, "archivedAt", "archived_at")),
    availabilityReason: textOf(
      pick(raw, "availabilityReason", "availability_reason", "reason"),
    ),
  };
}

/**
 * 这张卡可改绑的历史归档（只读；按话题收敛）。
 *
 * 只负责事实：版本 / 标题 / 可用性 / 是否可选；没有存储路径。cleaned 条目仍会返回，
 * 但 selectable=false —— 前端据此禁用，不把「归档存在」包装成「可以改绑」。
 */
export async function fetchCardArchives(
  boardId: string,
  cardId: string,
  topicId?: string | null,
  limit = 100,
): Promise<CardArchiveList> {
  const board = String(boardId || "").trim();
  const card = String(cardId || "").trim();
  const safeLimit = Math.min(100, Math.max(1, Math.trunc(Number(limit) || 100)));
  const empty: CardArchiveList = {
    boardId: board,
    cardId: card,
    topicId: topicId === undefined || topicId === null ? "" : String(topicId).trim(),
    card: { exists: false, title: "", currentVersion: null },
    archives: [],
    total: 0,
  };
  if (!board || !card) return empty;
  // topicId 传 undefined / null = 不按话题过滤；传空串 = 只列「没有话题」的归档（精确匹配）。
  const topicParam =
    topicId === undefined || topicId === null
      ? ""
      : `&topic_id=${encodeURIComponent(String(topicId).trim())}`;
  const data = await request<JsonRecord>(
    `/api/interactive/boards/${encodeURIComponent(board)}/cards/${encodeURIComponent(card)}` +
      `/archives?limit=${safeLimit}${topicParam}`,
    { timeoutMs: API_TIMEOUT_MS.bulk },
  );
  const cardFacts = isRecord(pick(data, "card")) ? (pick(data, "card") as JsonRecord) : {};
  const listRaw = pick(data, "archives", "items");
  const archives: CardArchiveOption[] = [];
  if (Array.isArray(listRaw)) {
    for (const item of listRaw) {
      const option = normalizeArchiveOption(item);
      if (option) archives.push(option);
    }
  }
  const currentVersion = versionOf(pick(cardFacts, "currentVersion", "current_version"));
  return {
    boardId: textOf(pick(data, "boardId", "board_id")) || board,
    cardId: textOf(pick(data, "cardId", "card_id")) || card,
    topicId: textOf(pick(data, "topicId", "topic_id")) || empty.topicId,
    card: {
      exists: pick(cardFacts, "exists") === true,
      title: textOf(pick(cardFacts, "title")),
      currentVersion: currentVersion > 0 ? currentVersion : null,
    },
    archives,
    total: numberOf(pick(data, "total")) || archives.length,
  };
}

/**
 * 把**这一条**引用改绑到同一卡片的另一个真实历史版本（契约 §3.3 的 `/rebind`）。
 *
 * 服务端校验同板面 / 同话题 / 同卡片 / 非 cleaned；失败返回稳定 code，原引用保持不变，
 * 同一请求可重试。成功回执带更新后的摘要与详情，界面直接用它更新标签与侧栏。
 */
export async function rebindCardReference(
  refId: string,
  archiveId: string,
): Promise<CardReferenceRebindResult> {
  const id = String(refId || "").trim();
  const target = String(archiveId || "").trim();
  if (!id) throw new Error("缺少引用 id，无法改绑这次引用");
  if (!target) throw new Error("缺少目标版本，无法改绑这次引用");
  const data = await request<JsonRecord>(
    `/api/interactive/card-references/${encodeURIComponent(id)}/rebind`,
    {
      method: "POST",
      body: JSON.stringify({ archiveId: target }),
      timeoutMs: API_TIMEOUT_MS.write,
    },
  );
  const referenceRaw = pick(data, "reference");
  const reference = isRecord(referenceRaw)
    ? normalizeCardReference(referenceRaw)
    : normalizeCardReference({ ...data, refId: pick(data, "refId", "ref_id") ?? id });
  const detailRaw = pick(data, "detail");
  return {
    ok: data.ok !== false,
    changed: data.changed === true,
    deduped: data.deduped === true,
    refId: textOf(pick(data, "refId", "ref_id")) || reference?.refId || id,
    requestedRefId: textOf(pick(data, "requestedRefId", "requested_ref_id")) || id,
    messageId: textOf(pick(data, "messageId", "message_id")),
    previousArchiveId: textOf(pick(data, "previousArchiveId", "previous_archive_id")),
    archiveId: textOf(pick(data, "archiveId", "archive_id")) || target,
    reference: reference ?? null,
    detail: isRecord(detailRaw) ? normalizeDetail(detailRaw, reference?.refId || id) : null,
  };
}

/**
 * 移除**这一条**引用（契约 §3.3 的 `/detach`）。
 *
 * 只改本条关联，不删归档、不删卡片；重试同一个 refId 是幂等的。
 */
export async function detachCardReference(refId: string): Promise<{ ok: boolean; detached: boolean }> {
  const id = String(refId || "").trim();
  if (!id) throw new Error("缺少引用 id，无法移除这次引用");
  const data = await request<JsonRecord>(
    `/api/interactive/card-references/${encodeURIComponent(id)}/detach`,
    { method: "POST", timeoutMs: API_TIMEOUT_MS.write },
  );
  return {
    ok: data.ok !== false,
    detached: pick(data, "detached") === true || data.ok === true,
  };
}

/**
 * 片段消息分页（契约 §3.3）。
 *
 * `cardId` 非空时带上 `card_id`：服务端在 SQL 里过滤，返回的是**真实整话题**里
 * 引用过这张卡的记录（不是从当前缓存页里筛出来的），`total` 也是过滤后的真实总数。
 */
export async function fetchFragmentMessages(
  fragmentId: string,
  query: FragmentMessagesQuery = {},
): Promise<FragmentMessagePage> {
  const id = String(fragmentId || "").trim();
  if (!id) throw new Error("缺少片段 id，无法读取讨论记录");
  const offset = Math.max(0, Math.trunc(Number(query.offset) || 0));
  const limit = Math.min(200, Math.max(1, Math.trunc(Number(query.limit) || 50)));
  const cardId = String(query.cardId ?? "").trim();
  const suffix = cardId ? `&card_id=${encodeURIComponent(cardId)}` : "";
  const data = await request<JsonRecord>(
    `/api/fragments/${encodeURIComponent(id)}/messages?offset=${offset}&limit=${limit}${suffix}`,
    { timeoutMs: API_TIMEOUT_MS.bulk },
  );
  const messages: FragmentMessagePageItem[] = [];
  const listRaw = pick(data, "messages");
  if (Array.isArray(listRaw)) {
    for (const item of listRaw) {
      if (!isRecord(item)) continue;
      const messageId = textOf(pick(item, "id", "message_id")).trim();
      if (!messageId) continue;
      messages.push({
        id: messageId,
        role: textOf(pick(item, "role")),
        content: textOf(pick(item, "content")),
        content_type: textOf(pick(item, "content_type", "contentType")),
        created_at: textOf(pick(item, "created_at", "createdAt")),
        cardRefs: normalizeCardRefs(pick(item, "cardRefs", "card_refs", "references")),
      });
    }
  }
  return {
    fragment_id: textOf(pick(data, "fragment_id", "fragmentId")) || id,
    topic_id: textOf(pick(data, "topic_id", "topicId")),
    total: numberOf(pick(data, "total")) || messages.length,
    offset: numberOf(pick(data, "offset")) || offset,
    limit: numberOf(pick(data, "limit")) || limit,
    messages,
  };
}
