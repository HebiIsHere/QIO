/**
 * 提交相关的纯函数（子智能体 B 负责）。
 *
 * 契约：docs/interactive-mode-contract.md §1.4 / §1.5 / §4.4。
 *
 * 这里**只做展示用的推导**，不做权限判断：
 * 真正决定「哪些内容交给 QIO」的是服务端（从已保存状态推导，见
 * agent/interactive/submission.py）。`localVisibleRange` 只是让界面在服务端响应之前
 * 也能说清「未勾选 / 明确隐藏的不在其中」，规则与 models.visible_except_deleted 一致：
 * 文字卡要勾选（整卡一个许可，覆盖卡内文字 / 链接 / 代码）；材料（file：图片与其它文件都是文件卡的附件）默认在范围内；
 * 遗留 code / url 卡**整体不可见**（迁移完成前也不回退成可见）；reply / hidden / deleted 不在。
 */
import { isParticipating } from "./board";
import { endpointInVisibleRange, parseEndpoint } from "./linkEndpoints";
import { blocksToText, docFromCard } from "./textCard";
import type {
  AcceptanceLookup,
  BoardCard,
  BoardState,
  Expression,
  ExpressionKind,
  FrozenView,
  SubmissionResult,
  VisibleRange,
} from "./types";

export type SubmitStatusLike =
  | "idle"
  | "submitting"
  | "succeeded"
  | "failed"
  | "empty"
  | "duplicate"
  /** F10：没有拿到提交回执 —— 提交结果**未知**，不能假定成功或失败 */
  | "unknown";

export type SaveStatusLike = "idle" | "saving" | "saved" | "error";

export interface ChangeSummary {
  /** 作为「用户提出的表达」的改动（intentBearing=true） */
  bearing: Expression[];
  /** 仍然记录为板面变化，但不构成工作请求（材料增删、撤回等） */
  nonIntent: Expression[];
  /** 普通移动 / 缩放：只影响显示 */
  layoutOnly: Expression[];
  total: number;
  bearingCount: number;
  layoutCount: number;
  /** 是否有可提交内容：只有 layout_only 时没有 */
  hasContent: boolean;
  /** 一句话摘要（永远用文字说明，不靠颜色） */
  headline: string;
}

export interface VisibleRangeCounts {
  cards: number;
  notes: number;
  /** F4：可见结果卡数量（与注释分开报，不混为一谈） */
  results: number;
  materials: number;
  groups: number;
  links: number;
  notVisible: number;
}

/** 材料类卡片（契约 §2.2：code / url 不再是材料默认可见通道；2026-10-15 起材料只有 file）。 */
const MATERIAL_KINDS = ["file"];

/** 遗留的字符类卡片：迁移完成前**整体不可交付**（与服务端 LEGACY_TEXT_CARD_KINDS 一致）。 */
const LEGACY_TEXT_CARD_KINDS = ["code", "url"];

/**
 * 单张卡片是否在本次互动材料的范围内（与服务端 models.visible_except_deleted 一致）。
 *
 * 未许可的文字卡**整体**不可见：卡内文字、链接、代码与派生正文都进不去提交载荷。
 */
export function isVisibleCard(card: BoardCard): boolean {
  if (card.deleted) return false;
  if (LEGACY_TEXT_CARD_KINDS.includes(card.kind)) return false;
  // 唯一口径是 board.ts 的 participation（含 hidden 最高优先、旧数据迁移与 file 默认参与）。
  // 不能把 file 一律当可见：眼睛恢复只回到 displayed_excluded，提交必须排除。
  return isParticipating(card);
}

// --- F6：客户端冻结视图（显示态桥） -----------------------------------------
//
// 与 viewport.publishBoardArea 同一个模式：只读显示态，不进板面状态、不产生表达、不排保存。
// 画布在 scale 变化 / 卸载时发布；没发布过（jsdom / 画布未挂载）时是 null —— 提交时如实
// 传 null，绝不编造一个 scale。区域来自 viewport.readBoardArea()。

let liveScale: number | null = null;

export function publishBoardScale(scale: number | null): void {
  liveScale = typeof scale === "number" && Number.isFinite(scale) && scale > 0 ? scale : null;
}

export function readBoardScale(): number | null {
  return liveScale;
}

/**
 * 组装提交用的**冻结视图**（F6）：板面坐标下的可见区域 + 当前缩放。
 * 任何一项量不到（null / 非有限数 / 面积或缩放不为正）→ 整体返回 null（不编造）。
 */
export function frozenViewPayload(
  area: { x: number; y: number; w: number; h: number } | null | undefined,
  scale: number | null | undefined,
): FrozenView | null {
  if (!area || typeof scale !== "number" || !Number.isFinite(scale) || scale <= 0) return null;
  if (![area.x, area.y, area.w, area.h].every((value) => Number.isFinite(value))) return null;
  if (!(area.w > 0) || !(area.h > 0)) return null;
  return { x: area.x, y: area.y, w: area.w, h: area.h, scale };
}

/** 本地预览用的可见范围（权威结果以服务端为准）。 */
export function localVisibleRange(state: BoardState | null | undefined): VisibleRange {
  const cards = state?.cards ?? [];
  const visible = cards.filter(isVisibleCard);
  const ids = new Set(visible.map((card) => card.id));
  const groups = (state?.groups ?? [])
    .filter((group) => !group.deleted && group.members.some((id) => ids.has(id)))
    .map((group) => ({ ...group, members: group.members.filter((id) => ids.has(id)) }));
  const links = (state?.links ?? []).filter(
    (link) => !link.deleted && ids.has(link.src) && ids.has(link.dst),
  );
  const selection = (state?.selection ?? []).filter((id) => ids.has(id));
  const live = cards.filter((card) => !card.deleted);
  return {
    cards: visible,
    groups,
    links,
    selection,
    empty: visible.length === 0 && groups.length === 0 && links.length === 0,
    notVisibleCount: Math.max(0, live.length - visible.length),
  };
}

// --- #13：空提交的前端同口径判定 -------------------------------------------
//
// 只用于「按钮禁用 + 一句下一步提示」，**不是**权限或权威判定：最终 empty / duplicate
// 由服务端按已保存板上「上次成功提交的快照」求差得出（agent/interactive/submission.py）。
// 这里保证两件用户可感知的事与后端一致：
// 1) 空白文字卡本身不构成有效提交（即使它被勾选 / 参与）；
// 2) 独立的关系 / 分组 / 删除等变化算有效（不是只有「新增有字的卡」才算）。

export interface EffectiveSubmissionChange {
  kind: ExpressionKind;
  cardIds: string[];
  summary: string;
}

/** 后端 _meta_key 同口径：meta.display 只是图片显示比例，不参与内容语义。 */
function semanticMetaKey(meta: unknown): string {
  const source = meta && typeof meta === "object" ? (meta as Record<string, unknown>) : {};
  const semantic: Record<string, unknown> = {};
  for (const key of Object.keys(source).sort()) {
    if (key === "display") continue;
    semantic[key] = source[key];
  }
  return stableStringify(semantic);
}

function stableStringify(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value) ?? "null";
  if (Array.isArray(value)) return "[" + value.map(stableStringify).join(",") + "]";
  const record = value as Record<string, unknown>;
  return (
    "{" +
    Object.keys(record)
      .sort()
      .map((key) => JSON.stringify(key) + ":" + stableStringify(record[key]))
      .join(",") +
    "}"
  );
}

/** 卡片「意思」：与后端 _card_meaning 同一口径（不含位置 / 大小 / 折叠 / 书签）。 */
function cardMeaning(card: BoardCard): string {
  return JSON.stringify([card.kind, String(card.content ?? ""), semanticMetaKey(card.meta)]);
}

/** 空白文字卡：没有正文、也不是由旧 code / url 迁移来的（meta.language / meta.url）。 */
export function isBlankTextCard(card: BoardCard): boolean {
  if (card.kind !== "text") return false;
  if (String(card.content ?? "").trim().length > 0) return false;
  const meta = card.meta && typeof card.meta === "object" ? card.meta : {};
  if (typeof (meta as Record<string, unknown>).language === "string") return false;
  const url = (meta as Record<string, unknown>).url;
  if (url && typeof url === "object") return false;
  return true;
}

/** 一张可见卡片本身是否携带可提交内容（空白文字卡不算；材料 / 有正文的卡算）。 */
export function cardHasEffectiveContent(card: BoardCard): boolean {
  if (isBlankTextCard(card)) return false;
  return true;
}

function linkKey(link: { src: string; dst: string; direction?: boolean }): string {
  const src = String(link.src ?? "");
  const dst = String(link.dst ?? "");
  return link.direction ? src + "->" + dst : [src, dst].sort().join("<->");
}

/**
 * 由前后两份（都投影到可见范围）的板面状态求差，返回**有效改动**类别。
 * 与后端 diff_states 的粗粒度同口径：位置 / 大小等布局变化不产生改动（layout_only 不算内容）。
 */
export function effectiveSubmissionChanges(
  candidate: BoardState | null | undefined,
  baseline?: BoardState | null,
): EffectiveSubmissionChange[] {
  const after = localVisibleRange(candidate);
  const before = localVisibleRange(baseline);
  const changes: EffectiveSubmissionChange[] = [];
  const beforeCards = new Map(before.cards.map((card) => [card.id, card]));
  const afterCards = new Map(after.cards.map((card) => [card.id, card]));

  for (const card of after.cards) {
    if (beforeCards.has(card.id)) continue;
    if (!cardHasEffectiveContent(card)) continue;
    changes.push({
      kind: card.kind === "reply" ? "result_added" : card.kind === "text" ? "note_added" : "material_added",
      cardIds: [card.id],
      summary: card.kind === "text" ? "新增文字卡" : "新增材料",
    });
  }
  for (const card of before.cards) {
    if (afterCards.has(card.id)) continue;
    if (!cardHasEffectiveContent(card)) continue;
    changes.push({
      kind: card.kind === "reply" ? "result_updated" : card.kind === "text" ? "note_deleted" : "material_removed",
      cardIds: [card.id],
      summary: card.kind === "text" ? "撤回文字卡" : "移除材料",
    });
  }
  for (const card of after.cards) {
    const old = beforeCards.get(card.id);
    if (!old) continue;
    if (cardMeaning(old) === cardMeaning(card)) continue;
    changes.push({
      kind: card.kind === "text" ? "note_edited" : "material_added",
      cardIds: [card.id],
      summary: "修改内容",
    });
  }

  const beforeLinks = new Map(before.links.map((link) => [linkKey(link), link]));
  const afterLinks = new Map(after.links.map((link) => [linkKey(link), link]));
  for (const [key, link] of afterLinks) {
    if (!beforeLinks.has(key)) {
      changes.push({ kind: "link_added", cardIds: [link.src, link.dst].filter(Boolean), summary: "新增关系" });
    }
  }
  for (const [key, link] of beforeLinks) {
    if (!afterLinks.has(key)) {
      changes.push({ kind: "link_removed", cardIds: [link.src, link.dst].filter(Boolean), summary: "移除关系" });
    }
  }

  const beforeGroups = new Map(before.groups.map((group) => [group.id, group]));
  const afterGroups = new Map(after.groups.map((group) => [group.id, group]));
  for (const [id, group] of afterGroups) {
    const old = beforeGroups.get(id);
    if (!old) changes.push({ kind: "group_formed", cardIds: [...group.members], summary: "新建分组" });
    else if (String(old.name ?? "") !== String(group.name ?? "")) {
      changes.push({ kind: "group_renamed", cardIds: [...group.members], summary: "重命名分组" });
    } else if ([...old.members].sort().join("|") !== [...group.members].sort().join("|")) {
      changes.push({ kind: "group_membership_changed", cardIds: [...group.members], summary: "调整分组" });
    }
  }
  for (const [id, group] of beforeGroups) {
    if (!afterGroups.has(id)) changes.push({ kind: "group_membership_changed", cardIds: [...group.members], summary: "解散分组" });
  }

  return changes;
}

/** 这次提交是否有任何可提交的有效内容（空白卡不算；关系 / 删除算）。 */
export function hasEffectiveSubmissionContent(
  candidate: BoardState | null | undefined,
  baseline?: BoardState | null,
): boolean {
  const range = localVisibleRange(candidate);
  if (range.cards.some(cardHasEffectiveContent)) return true;
  if (range.groups.length > 0 || range.links.length > 0) return true;
  return effectiveSubmissionChanges(candidate, baseline).length > 0;
}

export function visibleRangeCounts(range: VisibleRange | null | undefined): VisibleRangeCounts {
  const cards = range?.cards ?? [];
  return {
    cards: cards.length,
    notes: cards.filter((card) => card.kind === "text").length,
    results: cards.filter((card) => card.kind === "reply").length,
    materials: cards.filter((card) => MATERIAL_KINDS.includes(card.kind)).length,
    groups: range?.groups?.length ?? 0,
    links: range?.links?.length ?? 0,
    notVisible: range?.notVisibleCount ?? 0,
  };
}

/** 互动材料范围的展示文案：明确写出「未勾选的不在其中」。 */
export function visibleRangeText(range: VisibleRange | null | undefined): string {
  if (!range) {
    return "服务端还没有返回本次互动材料的范围：未勾选与明确隐藏的注释不会被查看，也不会进入提交载荷。";
  }
  const counts = visibleRangeCounts(range);
  if (counts.cards === 0 && counts.groups === 0 && counts.links === 0) {
    return "本次作为互动材料的范围是空的：没有任何内容会被交给 QIO（未勾选与明确隐藏的注释不在其中）。";
  }
  const parts = [`注释 ${counts.notes} 条`, `材料 ${counts.materials} 项`];
  if (counts.results > 0) parts.push(`结果卡 ${counts.results} 张`);
  if (counts.groups > 0) parts.push(`组 ${counts.groups} 个`);
  if (counts.links > 0) parts.push(`关系 ${counts.links} 条`);
  const tail =
    counts.notVisible > 0
      ? `另有 ${counts.notVisible} 张卡片不在其中（未勾选的注释与结果卡、明确隐藏的卡片都不会被查看）。`
      : "没有被排除的卡片。";
  return `本次作为互动材料：${parts.join("、")}。${tail}`;
}

/* ------------------------------------------------------------------------
 * PDF 02：三类事实分开呈现（提交前范围 / 可提交的有效改动 / 提交后真实交付）
 *
 * 三条硬规则：
 * 1. 计数必须有明确对象（卡片 / 组 / 关系），**不把材料条数当成改动条数**；
 * 2. 改动按**真实对象 id** 合并（cardIds / groupId / linkId），同一对象的重复事件只占一行，
 *    合并只发生在展示层，原始事件一条都不删（审计 / 历史仍可复查）；
 * 3. 交付只说回执里真实写着的：delivered === true 才是「已收到」，
 *    delivered === false 说「未交付 + 真实原因」，拿不到回执说「交付状态未知」。
 * ---------------------------------------------------------------------- */

export interface SendRangeCounts {
  /** 参与的文字卡（kind=text） */
  notes: number;
  /** 材料（文件卡的附件，kind=file） */
  materials: number;
  /** 结果卡（kind=reply） */
  results: number;
  groups: number;
  links: number;
  /** 对象总数 = 卡片 + 组 + 关系（不是材料条数） */
  total: number;
  empty: boolean;
}

/** 提交前范围：按对象分类计数（与服务端 visibleRange 同一形状）。 */
export function sendRangeCounts(range: VisibleRange | null | undefined): SendRangeCounts {
  const counts = visibleRangeCounts(range);
  const total = counts.cards + counts.groups + counts.links;
  return {
    notes: counts.notes,
    materials: counts.materials,
    results: counts.results,
    groups: counts.groups,
    links: counts.links,
    total,
    empty: total === 0,
  };
}

/* ------------------------------------------------------------------------
 * 提交前范围的**对象清单**（只读派生的唯一口径）
 *
 * 输入是 store.participationRange（它本身来自 participationVisibleRange），
 * 这里只把它展开成用户能核对的对象行：卡片 / 组 / 关系各有稳定键与真实对象 id。
 * 绝不另算第二份范围，也不拿上次提交 / 服务端旧回执里的范围补本次清单。
 *
 * 额外校验（只收窄、不扩大）：
 * - 卡片：隐藏 / 取消参与 / 已删除 / 遗留 code-url 一律不出现；
 * - 组：至少一名仍在行里的参与成员，成员按参与范围过滤；
 * - 关系：两端都还能解析成范围内的卡片 / 组，否则整条不出现。
 * ---------------------------------------------------------------------- */

export type SubmissionObjectRole = "note" | "material" | "result" | "group" | "link" | "other";

/** 「将发送」清单的一行：一行 = 一个真实对象（键按对象 id 稳定生成）。 */
export interface SubmissionObjectRow {
  /** 稳定列表键：card:<id> / group:<id> / link:<id> */
  key: string;
  objectKind: "card" | "group" | "link";
  /** 真实对象 id（不是事件 id） */
  objectId: string;
  role: SubmissionObjectRole;
  /** 用户能认出的名字：文件名 / 文字卡摘要 / 组名 / 关系两端 */
  label: string;
  /** 补充说明：材料 / 文字卡 / 结果卡 / 组成员数 / 关系含义 */
  detail: string;
}

const SEND_LABEL_LIMIT = 40;

function compactLabel(value: unknown, limit = SEND_LABEL_LIMIT): string {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  return text.length > limit ? text.slice(0, limit) + "…" : text;
}

function firstContentLine(value: unknown): string {
  return (
    String(value ?? "")
      .split(/\r?\n/)
      .map((line) => line.trim())
      .find((line) => line.length > 0) ?? ""
  );
}

/** 文字卡 / 结果卡的纯文本（meta.doc 优先；旧数据退回 content）。 */
function cardTextBody(card: Pick<BoardCard, "kind" | "content" | "meta">): string {
  if (card.kind === "text" || card.kind === "reply") {
    const text = blocksToText(docFromCard(card)).trim();
    if (text) return text;
  }
  return String(card.content ?? "").trim();
}

function fileCardLabel(card: Pick<BoardCard, "kind" | "meta" | "content">): string {
  const meta = (card.meta ?? {}) as Record<string, unknown>;
  const block = meta.file && typeof meta.file === "object" ? (meta.file as Record<string, unknown>) : null;
  const names = [block?.filename, block?.name, meta.filename, meta.name, meta.title];
  for (const name of names) {
    const text = compactLabel(name);
    if (text) return text;
  }
  return "未命名附件";
}

/** 面向用户的对象名：材料用文件名，文字卡 / 结果卡用短正文，缺失时用中性回退。 */
export function submissionCardLabel(card: BoardCard): string {
  if (card.kind === "file") return fileCardLabel(card);
  if (card.kind === "text") {
    return compactLabel(firstContentLine(cardTextBody(card))) || "未命名文字卡";
  }
  if (card.kind === "reply") {
    return compactLabel(firstContentLine(cardTextBody(card))) || "未命名结果卡";
  }
  if (card.kind === "code") return "代码卡";
  if (card.kind === "url") return "网址卡";
  return "卡片";
}

function submissionCardDetail(card: BoardCard): string {
  if (card.kind === "file") return "材料";
  if (card.kind === "reply") return cardTextBody(card) ? "结果卡" : "空白内容 · 结果卡";
  if (card.kind === "text") return cardTextBody(card) ? "文字卡" : "空白内容";
  return "卡片";
}

function submissionEndpointLabel(
  raw: unknown,
  state: BoardState,
  options: { liveOnly?: boolean; includedCardIds?: readonly string[] } = {},
): string {
  const parsed = parseEndpoint(raw);
  if (!parsed.ok) return "";
  if (parsed.endpoint.kind === "group") {
    const group = state.groups.find(
      (item) => item.id === parsed.endpoint.id && (options.liveOnly ? !item.deleted : true),
    );
    if (!group) return "";
    if (options.includedCardIds) {
      const included = new Set(options.includedCardIds);
      if (!group.members.some((id) => included.has(id))) return "";
    }
    return compactLabel(group.name) || "未命名组";
  }
  const card = state.cards.find(
    (item) => item.id === parsed.endpoint.id && (options.liveOnly ? !item.deleted : true),
  );
  if (!card) return "";
  return submissionCardLabel(card);
}

/**
 * 把范围展开成「将发送」对象行。
 *
 * state 只用于两件事：取真实名称、校验对象仍有效；不改变范围本身。
 * 同一个对象 id 只出现一次，键固定为 `kind:id`（列表渲染稳定）。
 */
export function submissionObjectRows(
  range: VisibleRange | null | undefined,
  state?: BoardState | null,
): SubmissionObjectRow[] {
  const rows: SubmissionObjectRow[] = [];
  const seen = new Set<string>();
  const includedCards = new Map<string, BoardCard>();
  const cards = range?.cards ?? [];
  const groups = range?.groups ?? [];
  const links = range?.links ?? [];

  for (const candidate of cards) {
    const id = String(candidate?.id ?? "").trim();
    if (!id) continue;
    const card = state ? state.cards.find((item) => item.id === id) : candidate;
    if (!card || card.deleted) continue;
    /*
      有板面状态时按唯一参与规则再收窄一遍（隐藏 / 取消参与 / 遗留 code-url）；
      没有状态时范围本身就是权威输入（纯函数测试 / 旧调用），不再猜第二套参与判定。
    */
    if (state) {
      if (!isParticipating(card)) continue;
      if (card.kind === "code" || card.kind === "url") continue;
    }
    const key = "card:" + card.id;
    if (seen.has(key)) continue;
    seen.add(key);
    includedCards.set(card.id, card);
    rows.push({
      key,
      objectKind: "card",
      objectId: card.id,
      role: card.kind === "file" ? "material" : card.kind === "reply" ? "result" : card.kind === "text" ? "note" : "other",
      label: submissionCardLabel(card),
      detail: submissionCardDetail(card),
    });
  }

  const includedIds = [...includedCards.keys()];
  for (const candidate of groups) {
    const id = String(candidate?.id ?? "").trim();
    if (!id) continue;
    const group = state ? state.groups.find((item) => item.id === id) : candidate;
    if (!group || group.deleted) continue;
    const members = (group.members ?? candidate.members ?? []).filter((memberId) =>
      includedCards.has(memberId),
    );
    // 有板面状态时组必须至少有一名仍在清单里的参与成员；纯范围输入则信任范围本身。
    if (state && !members.length) continue;
    const key = "group:" + group.id;
    if (seen.has(key)) continue;
    seen.add(key);
    rows.push({
      key,
      objectKind: "group",
      objectId: group.id,
      role: "group",
      label: compactLabel(group.name) || "未命名组",
      detail: members.length ? `组 · ${members.length} 张卡片` : "组",
    });
  }

  for (const candidate of links) {
    const id = String(candidate?.id ?? "").trim();
    if (!id) continue;
    const link = state ? state.links.find((item) => item.id === id) : candidate;
    if (!link || link.deleted) continue;
    let srcLabel = "";
    let dstLabel = "";
    const meaning = String(link.meaning ?? "").trim();
    if (state) {
      // 关系端点的原有参与规则：两端都必须在范围内（组要求至少一名参与成员）。
      const ctx = {
        cards: state.cards,
        groups: state.groups,
        includedCardIds: includedIds,
      };
      if (!endpointInVisibleRange(link.src, ctx).ok || !endpointInVisibleRange(link.dst, ctx).ok) {
        continue;
      }
      srcLabel = submissionEndpointLabel(link.src, state, { liveOnly: true, includedCardIds: includedIds });
      dstLabel = submissionEndpointLabel(link.dst, state, { liveOnly: true, includedCardIds: includedIds });
    } else {
      // 没有板面状态时只能信任范围本身：名称退回端点原值（仍按 id 去重），不猜名字。
      srcLabel = compactLabel(candidate.src) || "关系端点";
      dstLabel = compactLabel(candidate.dst) || "关系端点";
    }
    if (!srcLabel || !dstLabel) continue;
    const key = "link:" + link.id;
    if (seen.has(key)) continue;
    seen.add(key);
    rows.push({
      key,
      objectKind: "link",
      objectId: link.id,
      role: "link",
      label: `${srcLabel} ${link.direction ? "→" : "—"} ${dstLabel}`,
      detail: `关系 · ${meaning || "含义待填写"}`,
    });
  }

  return rows;
}

/** 对象行的分类计数（与 sendRangeCounts 同一形状；总数 = 清单行数）。 */
export function submissionSendCounts(rows: SubmissionObjectRow[]): SendRangeCounts {
  const counts: SendRangeCounts = {
    notes: 0,
    materials: 0,
    results: 0,
    groups: 0,
    links: 0,
    total: rows.length,
    empty: rows.length === 0,
  };
  for (const row of rows) {
    if (row.role === "note") counts.notes += 1;
    else if (row.role === "material") counts.materials += 1;
    else if (row.role === "result") counts.results += 1;
    else if (row.role === "group") counts.groups += 1;
    else if (row.role === "link") counts.links += 1;
  }
  return counts;
}

/** 从同一份对象行生成计数句（清单与计数不会各算一份）。 */
export function sendRangeTextFromRows(
  rows: SubmissionObjectRow[],
  options: { compact?: boolean } = {},
): string {
  const counts = submissionSendCounts(rows);
  if (counts.empty) return "将发送 0 项：本次没有纳入提交的内容";
  if (options.compact) return `将发送 ${counts.total} 项`;
  const parts: string[] = [];
  if (counts.notes) parts.push(`${counts.notes} 文字卡`);
  if (counts.materials) parts.push(`${counts.materials} 材料`);
  if (counts.results) parts.push(`${counts.results} 结果卡`);
  if (counts.groups) parts.push(`${counts.groups} 组`);
  if (counts.links) parts.push(`${counts.links} 关系`);
  return parts.length ? `将发送 ${parts.join(" · ")}` : `将发送 ${counts.total} 项`;
}

/**
 * 提交前范围的一句话（宽窗按钮旁那一行）。
 * compact = 窄窗压成总数：可访问名称与展开核对仍保留完整对象清单。
 *
 * 传了 rows（组件里与清单同一份推导）就直接用；否则从范围即时展开。
 */
export function sendRangeText(
  range: VisibleRange | null | undefined,
  options: { compact?: boolean; state?: BoardState | null; rows?: SubmissionObjectRow[] } = {},
): string {
  if (!range) return "将发送：本次范围还没有读回来（以服务端结果为准）";
  const rows = options.rows ?? submissionObjectRows(range, options.state);
  return sendRangeTextFromRows(rows, options);
}

/** 合并行上显示的**对象类别**（真实 id 留在 data-object-id 里做合并与核对）。 */
export function objectKindLabel(kind: ObjectChangeRow["objectKind"]): string {
  const labels: Record<ObjectChangeRow["objectKind"], string> = {
    card: "卡片",
    group: "组",
    link: "关系",
    other: "记录",
  };
  return labels[kind] ?? "记录";
}

export type ObjectChangeAction = "added" | "updated" | "removed" | "display-only" | "other";

export interface ObjectChangeRow {
  /** 展示用的合并键：card:<id> / group:<id> / link:<id> / expr:<expressionId> */
  key: string;
  objectKind: "card" | "group" | "link" | "other";
  /** 真实对象 id（卡片 / 关系 / 组）；没有对象 id 时退回这条事件自己的 id */
  objectId: string;
  action: ObjectChangeAction;
  /** 合并进这一行的改动类别（去重，保持出现顺序） */
  kinds: ExpressionKind[];
  summary: string;
  intentBearing: boolean;
  /** 非空 = 这条变化不作为表达（逐字写原因，不靠颜色） */
  excludedReason: string;
  /**
   * 面向用户的对象名称：按板面里的真实对象取名；取不到时用中性回退。
   * 原始事件 / 枚举只留在审计里，不从这里直出。
   */
  objectName: string;
  /** 审计：合并进来的原始事件（绝不因为折叠而删除） */
  expressions: Expression[];
}

const OBJECT_ACTION_BY_KIND: Record<ExpressionKind, ObjectChangeAction> = {
  note_added: "added",
  note_edited: "updated",
  note_deleted: "removed",
  material_added: "added",
  material_removed: "removed",
  link_added: "added",
  link_removed: "removed",
  link_meaning_changed: "updated",
  group_formed: "added",
  group_merged: "updated",
  group_renamed: "updated",
  group_membership_changed: "updated",
  order_changed: "updated",
  ordered_changed: "updated",
  focus_selection: "other",
  layout_only: "display-only",
  result_added: "added",
  result_updated: "updated",
  // #13：空白卡只记录板面变化，本身不计入有效提交内容。
  blank_card_added: "display-only",
};

/** 同一对象多条事件时取哪个动作：删除 > 新增 > 修改 > 只影响显示 > 其它。 */
const OBJECT_ACTION_RANK: Record<ObjectChangeAction, number> = {
  removed: 4,
  added: 3,
  updated: 2,
  "display-only": 1,
  other: 0,
};

export function objectChangeActionLabel(action: ObjectChangeAction): string {
  const labels: Record<ObjectChangeAction, string> = {
    added: "新增",
    updated: "修改",
    removed: "删除",
    "display-only": "只影响显示",
    other: "记录",
  };
  return labels[action] ?? "记录";
}

function objectIdentityOf(expression: Expression): {
  objectKind: ObjectChangeRow["objectKind"];
  objectId: string;
  key: string;
} {
  const linkId = String(expression.linkId ?? "").trim();
  if (linkId) return { objectKind: "link", objectId: linkId, key: "link:" + linkId };
  const groupId = String(expression.groupId ?? "").trim();
  if (groupId) return { objectKind: "group", objectId: groupId, key: "group:" + groupId };
  const cardIds = (expression.cardIds ?? []).map((id) => String(id ?? "").trim()).filter(Boolean);
  if (cardIds.length) {
    return { objectKind: "card", objectId: cardIds[0], key: "card:" + cardIds[0] };
  }
  return { objectKind: "other", objectId: String(expression.id ?? ""), key: "expr:" + String(expression.id ?? "") };
}

function excludedReasonFor(row: {
  action: ObjectChangeAction;
  intentBearing: boolean;
  kinds: ExpressionKind[];
}): string {
  // 空白卡不是有效提交请求：无论后端给的 intentBearing 是什么，都按「不计入」说明。
  if (row.kinds.includes("blank_card_added")) return "空白卡片，不计入提交内容";
  if (row.kinds.some((kind) => !isKnownExpressionKind(kind))) return UNKNOWN_CHANGE_TEXT;
  if (row.action === "display-only") return "只影响显示，不作为表达";
  if (row.action === "other") return "系统记录的变化，不作为工作请求";
  if (!row.intentBearing) return "只记录变化，不作为工作请求";
  return "";
}

/** 这些事件本身没有「对象名」可读，摘要只是动作描述，不能顶替对象名称。 */
const NON_NAMING_CHANGE_KINDS = new Set<string>([
  "layout_only",
  "focus_selection",
  "order_changed",
  "ordered_changed",
  "blank_card_added",
]);

/** 原始枚举 / 类型标记：面向用户的文字里不允许直出。 */
function looksLikeInternalToken(text: string): boolean {
  const value = text.trim();
  if (!value) return false;
  return (
    /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(value) ||
    /\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/.test(value)
  );
}

/**
 * 从事件摘要里取出用户可读的「对象 / 内容」部分：
 * 去掉开头的改动类别、拒绝直出枚举标记；取不到就返回空串（由调用方给中性回退）。
 */
export function changeSummaryBody(kind: string, summary: string): string {
  const text = String(summary ?? "").trim();
  if (!text) return "";
  if (NON_NAMING_CHANGE_KINDS.has(kind)) return "";
  if (looksLikeInternalToken(text)) return "";
  let rest = text;
  for (let guard = 0; guard < 4; guard += 1) {
    const label = Object.values(KIND_LABELS).find(
      (candidate) => candidate !== UNKNOWN_CHANGE_TEXT && rest.startsWith(candidate),
    );
    if (!label) break;
    const next = rest.slice(label.length).replace(/^[：:\s·\-—]+/, "").trim();
    if (next === rest) break;
    rest = next;
  }
  if (!rest || looksLikeInternalToken(rest)) return "";
  return rest;
}

/** 行上的对象名：优先真实板面对象，其次摘要里的对象描述，最后按类别给中性回退。 */
function changeRowObjectName(
  row: ObjectChangeRow,
  state: BoardState | null | undefined,
): string {
  if (state) {
    if (row.objectKind === "card") {
      const card = state.cards.find((item) => item.id === row.objectId);
      if (card) return submissionCardLabel(card);
    } else if (row.objectKind === "group") {
      const group = state.groups.find((item) => item.id === row.objectId);
      if (group) return compactLabel(group.name) || "未命名组";
    } else if (row.objectKind === "link") {
      const link = state.links.find((item) => item.id === row.objectId);
      if (link) {
        const src = submissionEndpointLabel(link.src, state);
        const dst = submissionEndpointLabel(link.dst, state);
        if (src && dst) return `${src} ${link.direction ? "→" : "—"} ${dst}`;
        return "关系";
      }
    }
  }
  for (const expression of row.expressions) {
    const body = changeSummaryBody(expression.kind, expression.summary);
    if (body) return body;
  }
  if (row.kinds.includes("material_added") || row.kinds.includes("material_removed")) {
    return "未命名附件";
  }
  if (row.kinds.includes("result_added") || row.kinds.includes("result_updated")) {
    return "未命名结果卡";
  }
  if (
    row.kinds.includes("note_added") ||
    row.kinds.includes("note_edited") ||
    row.kinds.includes("note_deleted") ||
    row.kinds.includes("blank_card_added")
  ) {
    return "未命名文字卡";
  }
  if (row.objectKind === "group") return "未命名组";
  if (row.objectKind === "link") return "关系";
  return "未命名卡片";
}

/**
 * 把服务端求差得到的改动事件按**真实对象**合并成展示行。
 *
 * 不做的事：不推断服务端没给的事实、不删除原始事件、不因为合并就改变「是否作为表达」。
 * options.state 只用于取对象名称，不改变任何参与 / 求差判定。
 */
export function objectChangeRows(
  expressions: Expression[] | null | undefined,
  options: { state?: BoardState | null } = {},
): ObjectChangeRow[] {
  const list = expressions ?? [];
  const rows = new Map<string, ObjectChangeRow>();
  const order: string[] = [];
  for (const expression of list) {
    if (!expression) continue;
    const identity = objectIdentityOf(expression);
    const action = OBJECT_ACTION_BY_KIND[expression.kind] ?? "other";
    const existing = rows.get(identity.key);
    if (!existing) {
      order.push(identity.key);
      rows.set(identity.key, {
        key: identity.key,
        objectKind: identity.objectKind,
        objectId: identity.objectId,
        action,
        kinds: [expression.kind],
        summary: String(expression.summary ?? "").trim(),
        intentBearing: Boolean(expression.intentBearing),
        excludedReason: "",
        objectName: "",
        expressions: [expression],
      });
      continue;
    }
    existing.expressions.push(expression);
    if (!existing.kinds.includes(expression.kind)) existing.kinds.push(expression.kind);
    existing.intentBearing = existing.intentBearing || Boolean(expression.intentBearing);
    if (OBJECT_ACTION_RANK[action] > OBJECT_ACTION_RANK[existing.action]) {
      existing.action = action;
      const summary = String(expression.summary ?? "").trim();
      if (summary) existing.summary = summary;
    } else if (!existing.summary) {
      existing.summary = String(expression.summary ?? "").trim();
    }
  }
  return order.map((key) => {
    const row = rows.get(key)!;
    row.excludedReason = excludedReasonFor(row);
    row.objectName = changeRowObjectName(row, options.state);
    return row;
  });
}

/**
 * 提交后的**真实交付**（不是「已提交」的同义词）。
 *
 * - 只有回执明确 delivered === true 才说「已收到」；
 * - delivered === false 说「未交付」并给出真实原因；
 * - 没有回执 / 回执没说 → 「交付状态未知」，绝不代填成完成。
 * - 没有上一次提交事实且没有查证确认时返回空串：初次运行不把「后端没有记录」摆在主活动区。
 */
export function deliveryFactText(
  result: SubmissionResult | null | undefined,
  options: { acceptedByLookup?: boolean } = {},
): string {
  if (options.acceptedByLookup) {
    return "已收到：按本次请求身份向服务端查证确认（本机没有拿到完整回执，改动条数以服务端记录为准）";
  }
  if (!result) return "";
  const delivery = result.delivery;
  const count = Array.isArray(result.expressions) ? result.expressions.length : 0;
  const countText = count > 0 ? ` · 本次 ${count} 项改动已记录` : "";
  if (delivery?.delivered === true) {
    return `已收到：服务端已受理（${delivery.status || "accepted"}）${countText}`;
  }
  if (delivery?.delivered === false) {
    const reason = String(delivery.reason ?? "").trim() || "服务端没有给出受理结果";
    return `未交付：${reason}${countText}`;
  }
  return `交付状态未知：回执没有给出受理结果${countText}`;
}

/** 未知 / 未登记事件的统一中性说法（绝不把后端枚举直接给用户看）。 */
const UNKNOWN_CHANGE_TEXT = "其他变化";

const KIND_LABELS: Record<ExpressionKind, string> = {
  // 文字卡的改动按卡片叫法呈现（「注释/备注」是旧词，模型会误解成卡上的批注）。
  note_added: "新增文字卡",
  note_edited: "修改文字卡",
  note_deleted: "撤回文字卡",
  material_added: "新增材料",
  material_removed: "移除材料",
  link_added: "新增关系",
  link_removed: "移除关系",
  link_meaning_changed: "修改关系含义",
  group_formed: "形成组",
  group_merged: "合并组",
  group_renamed: "组改名",
  group_membership_changed: "组成员变化",
  order_changed: "调整顺序",
  ordered_changed: "有序设置变化",
  focus_selection: "关注范围",
  layout_only: "普通移动 / 缩放",
  // F4：可见结果卡的新增 / 正文变化
  result_added: "新增可见结果卡",
  result_updated: "可见结果卡内容变化",
  // #13：空白卡保留在板面，但本身不计为有效提交内容。
  blank_card_added: "空白卡片",
};

function isKnownExpressionKind(kind: string): kind is ExpressionKind {
  return Object.prototype.hasOwnProperty.call(KIND_LABELS, kind);
}

/** 已知事件给中文类别；未知枚举回退中性描述，不直出内部标记。 */
export function changeKindLabel(kind: ExpressionKind | string): string {
  return isKnownExpressionKind(kind) ? KIND_LABELS[kind] : UNKNOWN_CHANGE_TEXT;
}

/** 每条改动是否作为「用户提出的表达」，用文字写明（不能只靠颜色区分）。 */
export function changeBearingText(expression: Expression): string {
  if (expression.kind === "layout_only") return "只影响显示，不作为表达";
  return expression.intentBearing ? "作为表达" : "只记录变化，不作为工作请求";
}

/** 本次有效改动摘要（服务端求差的结果，或保存后重算的未提交改动）。 */
export function summarizeChanges(expressions: Expression[] | null | undefined): ChangeSummary {
  const list = expressions ?? [];
  const layoutOnly = list.filter((item) => item.kind === "layout_only");
  // 空白卡只保留在板面，**不是**一次有效的提交表达（后端把它归入 display-only）。
  // 摘要必须与改动行同一口径，否则会出现「6 项有效表达」里 5 项其实是空白卡。
  const blankOnly = list.filter((item) => item.kind === "blank_card_added");
  const rest = list.filter((item) => item.kind !== "layout_only" && item.kind !== "blank_card_added");
  const bearing = rest.filter((item) => item.intentBearing);
  const nonIntent = rest.filter((item) => !item.intentBearing);

  const parts: string[] = [];
  if (!list.length) {
    parts.push("本次还没有可提交的改动");
  } else if (bearing.length) {
    parts.push(`本次有 ${bearing.length} 项有效表达`);
  } else if (rest.length) {
    parts.push(`本次有 ${rest.length} 项板面变化，都不构成工作请求`);
  } else if (layoutOnly.length) {
    // 只有普通移动 / 缩放时仍然是「板面变化」，只是不构成工作请求；
    // 不能与「只有空白卡」混成同一句「没有可提交的有效改动」。
    parts.push(`本次有 ${layoutOnly.length} 项板面变化，都不构成工作请求`);
  } else {
    parts.push("本次没有可提交的有效改动");
  }
  if (bearing.length && nonIntent.length) {
    parts.push(`其中 ${nonIntent.length} 项只记录变化（材料增删、撤回、结果卡变化等）`);
  }
  if (layoutOnly.length) {
    parts.push(`${layoutOnly.length} 项普通移动 / 缩放只影响显示`);
  }
  if (blankOnly.length) {
    parts.push(`${blankOnly.length} 项空白卡只保留在板面，不计入提交内容`);
  }
  return {
    bearing,
    nonIntent,
    layoutOnly,
    total: list.length,
    bearingCount: bearing.length,
    layoutCount: layoutOnly.length,
    hasContent: rest.length > 0,
    headline: parts.join("；"),
  };
}

/** 「未提交 / 已提交」状态标签（同时给文字，不靠颜色）。 */
export function submitStateLabel(
  status: SubmitStatusLike,
  options: { pendingCount?: number; hasSubmission?: boolean } = {},
): string {
  const pending = options.pendingCount ?? 0;
  const hasSubmission = Boolean(options.hasSubmission);
  if (status === "submitting") return "正在提交";
  if (status === "unknown") return "提交结果未知";
  if (status === "failed") return "提交失败（未提交）";
  if (status === "empty") return "无内容可提交";
  if (status === "duplicate") return "未重复提交";
  if (status === "succeeded") return "已提交";
  if (!hasSubmission) return "未提交";
  return pending > 0 ? "已提交过：有新的改动尚未提交" : "已提交：没有新的改动";
}

export interface SubmitStatusContext {
  result?: SubmissionResult | null;
  pendingCount?: number;
  error?: string | null;
  /**
   * 内容保留情况：由 {@link submitFailureBrief} 按**当前事实**给出。
   * 传了就照它说，不传才退回固定说法（板面保存也失败时固定说法会不准确）。
   */
  retention?: string;
}

/** 提交状态说明：说清做了什么、没做什么，绝不假装 QIO 已经理解。 */
export function submitStatusText(
  status: SubmitStatusLike,
  context: SubmitStatusContext = {},
): string {
  const pending = context.pendingCount ?? 0;
  switch (status) {
    case "submitting":
      return "正在提交：先保存板面，再让服务端算出差值（这一步才会调用 QIO 入口）。";
    case "succeeded": {
      const count = context.result?.expressions?.length ?? 0;
      const cleared = context.result?.checkedCleared?.length ?? 0;
      const delivery = context.result?.delivery;
      // 受理与理解分开（契约 §14.1）：delivered=true 只表示「已可靠受理」，
      // 不等于模型已经理解完成；这里必须如实说明下一步，不能假装已经懂。
      const understanding =
        delivery?.delivered === true
          ? `已受理（${delivery.status ?? "accepted"}）：QIO 正在读取本次材料并真实理解；` +
            "模型失败会记在理解记录上（可从保存的快照重试），不影响本次提交"
          : delivery?.reason ||
            "本次表达已记录，但没有可靠受理：改动与勾选已保留，可以直接再试一次";
      return [
        `已提交：本次 ${count} 项改动已记录`,
        understanding,
        cleared > 0 ? `提交成功后已自动取消 ${cleared} 条注释的勾选（不是删除或撤回）` : "",
      ]
        .filter(Boolean)
        .join("；");
    }
    case "failed":
      return `提交失败：${context.error || "原因未知"}；${
        context.retention || "本次改动与注释勾选已保留，基准没有更新，可以直接再试一次。"
      }`;
    case "unknown":
      /**
       * F10：没有回执 ≠ 失败。服务端可能已经受理，所以既不宣称成功、也不诱导重复提交。
       */
      return `提交结果未知：${context.error || "没有拿到服务端回执"}；这次提交可能已经受理，改动与勾选都保留，请先确认结果再决定是否重试。`;
    case "empty":
      return "没有可提交内容：只有普通移动 / 缩放，或本次没有互动材料内容；未更新基准、未调用 QIO。";
    case "duplicate":
      return "与上次成功提交内容一致：未重复提交、未更新基准、未调用 QIO。";
    default:
      return pending > 0
        ? `尚未提交：当前有 ${pending} 项改动还没有交给 QIO。编辑与保存都不会调用 QIO。`
        : "尚未提交：编辑与保存都不会调用 QIO，点「提交」才会把本次互动材料的表达交给 QIO。";
  }
}

/** 结果里带的诊断文字（服务端返回的失败说明或投递原因） */
function resultDiagnostic(result?: SubmissionResult | null): string {
  return String(result?.submission?.error || result?.delivery?.reason || "").trim();
}

/**
 * 提交失败默认区要说的三件事（契约 §11.6）。
 *
 * 分层：{@link reason} 与 {@link retention} 是**默认就要看见**的（不必展开详情）；
 * {@link detail} 是较长诊断，放进详情区，但不是了解基本失败原因的必经入口。
 */
export interface SubmitFailureBrief {
  /** 本次请求的简短真实原因（不是上一次提交结果里的原因） */
  reason: string;
  /** 内容保留情况：单独一句，按当前事实说（板面保存也失败时不许说「已保存」） */
  retention: string;
  /** 下一步：直接说明点哪个按钮、会发生什么 */
  nextStep: string;
  /** 较长诊断（详情区）：保存失败原因、上一次提交返回的说明、范围与改动列表的指引 */
  detail: string;
}

export interface SubmitFailureContext {
  /** 本次请求的状态；只有 failed 才给失败说明 */
  status: SubmitStatusLike;
  /** 本次请求的真实原因（store.submitError） */
  error?: string | null;
  /** 当前板面保存状态与原因：用来准确说明保留情况 */
  saveStatus?: SaveStatusLike;
  saveError?: string | null;
  dirty?: boolean;
  /**
   * 上一次提交结果：**只**用于详情里的排查信息。
   *
   * 唯一的例外是「服务端直接返回失败结果」这条路：那时异常路径没有设置本次原因，
   * 这份结果本身就是本次的事实（status 也是 failed），所以可以当原因用。
   */
  lastResult?: SubmissionResult | null;
}

/**
 * 提交失败的默认说明（契约 §11.6 / §11.8）。
 *
 * 取原因的规则（顺序固定、可被单测证明）：
 * 1. 本次请求自己的原因优先（store.submitError）—— 上一次提交结果里的原因**绝不能**冒充本次；
 * 2. 本次没有原因、而最后一次提交结果本身就是失败结果时，用这份结果的说明（它就是本次的事实）；
 * 3. 都拿不到就如实说「没有拿到原因」，不编造。
 */
export function submitFailureBrief(context: SubmitFailureContext): SubmitFailureBrief | null {
  if (context?.status !== "failed") return null;
  const current = String(context.error ?? "").trim();
  const diagnostic = resultDiagnostic(context.lastResult);
  const fromResult = !current && context.lastResult?.status === "failed";
  const reason = current || (fromResult ? diagnostic : "") || "本次没有拿到失败原因";

  const saveFailed = context.saveStatus === "error";
  const savePending = !saveFailed && (context.saveStatus === "saving" || context.dirty === true);
  const retention = saveFailed
    ? "板面改动也保存失败了：内容还在这一页，还没有存到服务器；本次注释勾选保留。"
    : savePending
      ? "板面还有改动没有保存到服务器；本次注释勾选保留，上次成功提交的基准没有更新。"
      : "已保存的板面与本次注释勾选都保留，上次成功提交的基准没有更新。";
  const nextStep = saveFailed
    ? "可以直接点「重新提交」再试一次：会先重新保存板面，再提交。"
    : "可以直接点「重新提交」再试一次。";

  const saveError = String(context.saveError ?? "").trim();
  // 详情里先给「不会丢改动」那句较长诊断（只说保留情况，原因已经写在默认区，不重复、也不误标来源）
  const keepSentence = submitFailureText(null, saveFailed);
  const detail = [
    keepSentence,
    saveFailed && saveError ? `保存失败原因：${saveError}` : "",
    !fromResult && diagnostic ? `上一次提交返回的说明（供排查）：${diagnostic}` : "",
    "本次互动材料的范围与改动列表在下面的详情里；重试会先重新保存板面，再重新提交。",
  ]
    .filter(Boolean)
    .join("；");

  return { reason, retention, nextStep, detail };
}

/**
 * 失败时到底保留了什么（较长诊断句，详情区用；不要把失败说成「没保存」）。
 *
 * saveFailed = true（板面保存也失败）时不再声称「已保存的板面都保留」。
 */
export function submitFailureText(result: SubmissionResult | null | undefined, saveFailed = false): string {
  const error = resultDiagnostic(result);
  const keep = saveFailed
    ? "提交失败不会丢改动：改动还在这台机器的当前页面里，但板面还没有保存到服务器，本次注释勾选保留"
    : "提交失败不会丢改动：已保存的板面、本次注释勾选都保留，上次成功提交的基准没有被更新";
  return [keep, error ? `失败原因：${error}` : ""].filter(Boolean).join("；");
}

/** 保存状态说明（保存与提交是两件事）。 */
export function saveStateText(
  status: SaveStatusLike,
  dirty: boolean,
  lastSavedAt: string | null,
): string {
  if (status === "saving") return "正在保存板面…（保存不调用 QIO）";
  if (status === "error") return "保存失败：改动还在本地，未提交，也未调用 QIO";
  if (dirty) return "有改动尚未保存（保存不调用 QIO）";
  if (lastSavedAt) return `已保存（${formatTime(lastSavedAt)}），保存不调用 QIO`;
  return "尚未保存过（保存不调用 QIO）";
}

/** 草稿与自动保存的真实时机（不承诺未保存的输入能恢复）。 */
export function draftHintText(): string {
  return [
    "文字输入停止约 0.6 秒后保存为草稿，板面操作停止约 0.45 秒后自动保存",
    "草稿不是提交内容，重新打开会恢复已保存的草稿且仍未提交",
    "意外退出只保证已经保存的内容能恢复，不承诺未保存的输入能恢复",
  ].join("；");
}

export function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/* ------------------------------------------------------------------------
 * 契约 §1.3：稳定提交请求身份（纯函数，不做 IO、不碰 store）
 *
 * 一次提交请求在**发出之前**就有身份，服务端按 (boardId, clientRequestId) 做幂等：
 * 同身份重试返回原事实，同身份但内容不同按冲突拒绝。前端在这里只负责
 * 「生成 / 校验 / 归属判定 / 本机台账的序列化」，持久化由 store 调用 localStorage 完成。
 *
 * 身份**不是**受理证据：拿它去查证（`fetchAcceptance`）命中的记录才是证据（§1.1.4）。
 * ---------------------------------------------------------------------- */

/** 请求身份前缀：可读、可核对，并与服务端其它 id 明确区分。 */
export const SUBMISSION_REQUEST_ID_PREFIX = "creq_";

/** 本机台账的 localStorage 键前缀（每个板面一条未决身份）。 */
export const SUBMISSION_IDENTITY_STORAGE_PREFIX = "qio.interactive.pending-submission.";

/**
 * 这一次**未决**提交的稳定身份。
 *
 * `baseStateVersion` / `note` 是这次提交的内容依据：同身份但这两项不同，
 * 服务端会按冲突拒绝 —— 所以前端只在两项都没变时才复用同一个身份。
 */
export interface SubmissionIdentity {
  clientRequestId: string;
  boardId: string;
  /** 这次提交基于的服务器版本（拿不到时为 null） */
  baseStateVersion: number | null;
  /** 这次提交的说明（提交载荷里的 note） */
  note: string;
  /** 本机**生成身份**的时间：只用于展示与本地排序，**不得**作为受理证据 */
  createdAt: number;
  /**
   * 本机台账额外保存的**发起归属**（只在本地台账里使用；提交请求只发送 clientRequestId）。
   *
   * - 新台账：ownerBoardId === boardId，ownerTopicId 为发起时的话题（空串 = 当时没有话题）；
   * - 旧台账：两项都没有 = 归属未知。旧记录缺少话题时只允许可信的服务端绑定补足，
   *   补不齐就跳过自动展开（绝不拿恢复时的当前话题猜）。
   */
  ownerBoardId?: string | null;
  ownerTopicId?: string | null;
}

const REQUEST_ID_RE = /^creq_[A-Za-z0-9_-]{8,}$/;

function randomSuffix(): string {
  const cryptoLike = (globalThis as { crypto?: { getRandomValues?: (array: Uint8Array) => Uint8Array } })
    .crypto;
  const bytes = new Uint8Array(12);
  if (typeof cryptoLike?.getRandomValues === "function") {
    cryptoLike.getRandomValues(bytes);
    return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  }
  return (Math.random().toString(16).slice(2) + Date.now().toString(16)).padEnd(24, "0").slice(0, 24);
}

/** 生成一个新的请求身份（发出提交**之前**调用）。 */
export function newSubmissionRequestId(): string {
  return `${SUBMISSION_REQUEST_ID_PREFIX}${Date.now().toString(36)}_${randomSuffix()}`;
}

/** 这个值能不能作为请求身份送去服务端（空字符串 = 旧客户端，不参与幂等）。 */
export function isUsableSubmissionRequestId(value: unknown): value is string {
  return typeof value === "string" && REQUEST_ID_RE.test(value.trim());
}

/**
 * 这一次提交该用哪个身份：**内容没变就沿用**，变了（或没有）就新建。
 *
 * 「内容」= 板面 id + 基准版本 + 说明。沿用同一个身份是安全重试的前提：
 * 服务端会返回原事实，不会重复创建提交与理解请求（§1.1.2）。
 */
export function submissionIdentityFor(options: {
  boardId: string;
  baseStateVersion?: number | null;
  note?: string;
  existing?: SubmissionIdentity | null;
  now?: number;
  makeId?: () => string;
}): SubmissionIdentity {
  const existing = options.existing ?? null;
  const wanted = {
    boardId: options.boardId,
    baseStateVersion: options.baseStateVersion ?? null,
    note: options.note ?? "",
  };
  if (existing && isUsableSubmissionRequestId(existing.clientRequestId) && submissionIdentityMatches(existing, wanted)) {
    return existing;
  }
  return {
    clientRequestId: (options.makeId ?? newSubmissionRequestId)(),
    boardId: wanted.boardId,
    baseStateVersion: wanted.baseStateVersion,
    note: wanted.note,
    createdAt: options.now ?? Date.now(),
  };
}

/** 身份是不是属于这一份内容（板面 / 基准版本 / 说明都一致）。 */
export function submissionIdentityMatches(
  identity: SubmissionIdentity | null | undefined,
  other: { boardId?: string; baseStateVersion?: number | null; note?: string },
): boolean {
  if (!identity) return false;
  if (typeof other.boardId === "string" && identity.boardId !== other.boardId) return false;
  if (other.baseStateVersion !== undefined) {
    const wanted = other.baseStateVersion ?? null;
    if ((identity.baseStateVersion ?? null) !== wanted) return false;
  }
  if (typeof other.note === "string" && identity.note !== other.note) return false;
  return true;
}

/** 这个身份能不能拿去查证（必须有可用的请求身份；没有身份就不许推断受理）。 */
export function canLookupAcceptance(identity: SubmissionIdentity | null | undefined): boolean {
  return Boolean(identity && identity.boardId && isUsableSubmissionRequestId(identity.clientRequestId));
}

/**
 * 查证结果是不是**这一次**提交的（契约 §1.1.3 / §1.1.4）：
 * 只认精确身份；服务端同时给出内容依据（版本 / 说明）时必须与这次请求一致。
 * 任何一项不符 = 不是这次提交的事实，界面不得据此认领受理。
 */
export function acceptanceMatchesIdentity(
  identity: SubmissionIdentity | null | undefined,
  acceptance: AcceptanceLookup | null | undefined,
): acceptance is AcceptanceLookup {
  if (!canLookupAcceptance(identity) || !acceptance) return false;
  if (!isUsableSubmissionRequestId(acceptance.clientRequestId)) return false;
  if (acceptance.clientRequestId !== identity!.clientRequestId) return false;
  if (typeof acceptance.submissionId !== "string" || acceptance.submissionId.length === 0) return false;
  if (
    typeof acceptance.baseStateVersion === "number" &&
    identity!.baseStateVersion !== null &&
    acceptance.baseStateVersion !== identity!.baseStateVersion
  ) {
    return false;
  }
  if (typeof acceptance.note === "string" && acceptance.note !== identity!.note) return false;
  return true;
}

export function serializeSubmissionIdentity(identity: SubmissionIdentity): string {
  /**
   * 旧形状（v1 + 身份）保持原样，方便旧版本读回；只有确实带了发起板面时才写 v2 归属。
   * ownerTopicId 即使是空串也原样保存：它表示「当时确定没有话题」，与旧记录的「未知」不同。
   */
  if (typeof identity.ownerBoardId !== "string" || identity.ownerBoardId.length === 0) {
    return JSON.stringify({ v: 1, ...identity });
  }
  return JSON.stringify({
    v: 2,
    ...identity,
    ownerBoardId: identity.ownerBoardId,
    ownerTopicId: typeof identity.ownerTopicId === "string" ? identity.ownerTopicId : null,
  });
}

/** 读回本机台账：形状不合法一律当没有（不许拿半条记录去当身份）。 */
export function parseStoredSubmissionIdentity(raw: string | null | undefined): SubmissionIdentity | null {
  if (typeof raw !== "string" || raw.length === 0) return null;
  let box: Partial<SubmissionIdentity> | null = null;
  try {
    box = JSON.parse(raw) as Partial<SubmissionIdentity>;
  } catch {
    return null;
  }
  if (!box || typeof box !== "object") return null;
  if (!isUsableSubmissionRequestId(box.clientRequestId)) return null;
  if (typeof box.boardId !== "string" || box.boardId.length === 0) return null;
  const version = typeof box.baseStateVersion === "number" && Number.isFinite(box.baseStateVersion)
    ? box.baseStateVersion
    : null;
  const identity: SubmissionIdentity = {
    clientRequestId: box.clientRequestId,
    boardId: box.boardId,
    baseStateVersion: version,
    note: typeof box.note === "string" ? box.note : "",
    createdAt: typeof box.createdAt === "number" && Number.isFinite(box.createdAt) ? box.createdAt : 0,
  };
  /**
   * 归属只在**同一条请求**里才可信：ownerBoardId 必须与身份板面逐字一致；
   * 缺 ownerBoardId（旧台账）或话题缺失都按「未知」处理，绝不把半条归属当事实。
   */
  const ownerBoardId = typeof box.ownerBoardId === "string" ? box.ownerBoardId.trim() : "";
  if (ownerBoardId && ownerBoardId === identity.boardId) {
    identity.ownerBoardId = ownerBoardId;
    identity.ownerTopicId = typeof box.ownerTopicId === "string" ? box.ownerTopicId : null;
  }
  return identity;
}

export function submissionIdentityStorageKey(boardId: string): string {
  return SUBMISSION_IDENTITY_STORAGE_PREFIX + String(boardId || "default");
}

/** 服务端的「同身份但内容不同」冲突（409 request_identity_conflict）。 */
export const REQUEST_IDENTITY_CONFLICT = "request_identity_conflict";

/** 这次失败是不是「同身份但内容不同」的服务端冲突（必须按冲突说明，不许认领受理）。 */
export function isRequestIdentityConflict(error: unknown): boolean {
  const status = (error as { status?: unknown } | null)?.status;
  const payload = (error as { payload?: { error?: unknown } | null } | null)?.payload;
  return status === 409 && payload?.error === REQUEST_IDENTITY_CONFLICT;
}

/**
 * 身份冲突的如实说明：服务端确实拒绝过，就要说清「没有创建提交、没有更新基准、
 * 没有调用模型」，并且下一次提交会换新身份（不能拿被拒的身份继续认领什么）。
 */
export function identityConflictText(): string {
  return (
    "服务端按同一个请求身份找到了内容不同的记录，已按冲突拒绝这次提交：" +
    "本次没有创建提交、没有更新基准、也没有调用模型。改动与勾选都保留；" +
    "下一次提交会使用新的请求身份。"
  );
}

/**
 * 受理情况不明时，界面要如实说明「查证到了什么」：
 * `confirmed` 为 false 时**必须**继续「结果未知」，不许改判失败，也不许诱导重复提交。
 */
export function acceptanceLookupText(options: {
  confirmed: boolean;
  reason?: string | null;
  replayed?: boolean;
}): string {
  if (options.confirmed) {
    const replayed = options.replayed
      ? "，且服务端返回的是原记录（没有重复创建提交与理解请求）"
      : "";
    return (
      "这次提交的回执在传输中丢了：已按同一个请求身份查证，服务端确认它已被可靠受理" +
      replayed +
      "，正在理解。不会重复提交。"
    );
  }
  // 文案 1：查证无记录时只说「暂未查到这次提交」（不诱导重复提交，也不假装失败）
  const why = String(options.reason ?? "").trim() || "暂未查到这次提交";
  return (
    "已按同一个请求身份向服务端查证：" +
    why +
    "。结果仍然未知：这次提交可能已经受理；" +
    "改动与勾选都保留，不会自动重复提交。"
  );
}
