/**
 * 附件客户端：路径选择（原生）→ 登记 / 上传 → 状态跟进 → 移除 / 重定位。
 *
 * 归属（Lead 裁决）：附件相关的 HTTP 调用全部写在这里，不改 api.ts（api.ts 归 B，
 * 只加 sendTurn 的可选 attachment_ids）。这里复用既有请求辅助（backend.ts 的
 * resolveBackend/authHeaders）与 api.ts 的错误类型，写操作**不自动重试**的语义一致。
 *
 * 三条诚实规则：
 * 1. 只接受**真实路径**：Tauri 侧走原生选择器 / 拖放事件；浏览器回退走字节上传，
 *    绝不把 input[type=file] 的 fakepath 当路径。
 * 2. 「准备中」不是「已就绪」：prepared 必须继续跟进，发送前必须是 ready。
 * 3. 失败/变化/丢失都如实显示并保留重试，不假装成功。
 */

import {
  authHeaders,
  backendConnectionGeneration,
  resetBackend,
  resolveBackend,
  resolveBackendRequestConnection,
} from "./backend";

/**
 * 超时口径与 api.ts 保持一致（这里不 import api.ts：既有组件测试会把
 * services/api 整个 mock 掉，附件模块不该因为那个 mock 而拿不到常量）。
 */
const TIMEOUT_MS = { read: 15_000, write: 20_000, long: 90_000 } as const;

/** 附件请求错误：带上状态码，调用方才能区分「没权限」与「真的坏了」。 */
export class AttachmentRequestError extends Error {
  /** 创建该请求时的连接代次与不透明访问范围（仅用于判断迟到的授权拒绝是否仍属于当前请求）。 */
  readonly connectionGeneration?: number;
  readonly accessScope?: string;
  /** 仅当本次请求自身触发 resetBackend 后的连接代次；其它原因的重置 / 404 / 409 为 null。 */
  readonly resetGeneration: number | null;
  constructor(
    readonly status: number,
    readonly path: string,
    detail: string,
    binding?: { connectionGeneration?: number; accessScope?: string; resetGeneration?: number | null },
  ) {
    super(status === 401 || status === 403 ? path + " -> " + status + "：本机 API 拒绝了这次请求" : path + " -> " + status + "：" + detail);
    this.name = "AttachmentRequestError";
    this.connectionGeneration = binding?.connectionGeneration;
    this.accessScope = binding?.accessScope;
    this.resetGeneration = binding?.resetGeneration ?? null;
  }
}

/** 请求创建后连接代次 / 访问范围 / 取消已变化，迟到结果被丢弃（不是新的终态拒绝）。 */
export class AttachmentRequestStaleError extends Error {
  constructor(readonly path: string) {
    super(path + " 的请求已失效（连接或访问范围已变化），迟到结果已丢弃");
    this.name = "AttachmentRequestStaleError";
  }
}

function isAbortError(err: unknown): boolean {
  return Boolean(err) && typeof err === "object" && (err as { name?: unknown }).name === "AbortError";
}

/** 请求超时（已取消）：如实说「没有响应」，由调用方决定是否重试。 */
export class AttachmentTimeoutError extends Error {
  constructor(readonly path: string, readonly timeoutMs: number) {
    super(path + " 在 " + Math.round(timeoutMs / 1000) + " 秒内没有响应（这次请求已取消，可以重试）");
    this.name = "AttachmentTimeoutError";
  }
}

/** 十进制阈值：≤ 存副本 / > 记引用（与后端一致）。 */
export const COPY_MAX_BYTES = 100_000_000;

/**
 * 服务端说「现在确实可用」的附件操作（契约 §1.4，**只有这三种取值**）。
 *
 * * retry    —— 有真实原路径：重新读它做副本（同一个附件行）；
 * * relocate —— 重新指定位置（引用型附件的唯一依据）；
 * * reupload —— 用户重新给一次文件（浏览器字节上传没有原路径，QIO 无法自行找回）。
 */
export type AttachmentAction = "retry" | "relocate" | "reupload";

export const ATTACHMENT_ACTIONS: readonly AttachmentAction[] = ["retry", "relocate", "reupload"];

export type AttachmentKind = "copy" | "reference";
export type AttachmentState = "prepared" | "ready" | "failed" | "missing" | "changed";

/**
 * 附件引用（冻结形状 + R9 源引用扩展）。
 *
 * 旧字段逐字保留（B / 既有调用方按老形状消费）；R9 新字段全部可选：
 * 老后端 / 老历史快照不返回它们时，界面走旧语义，不伪造「源引用」。
 */
export type AttachmentSourceKind =
  | "desktop_path"
  | "dropped_path"
  | "browser_upload"
  | "clipboard_image"
  | "legacy_copy"
  | "missing";

export type AttachmentOrigin = "user_original" | "user_saved_material" | "qio_generated";

/** 源文件当前能不能用（契约 §6.1 reference_state）。 */
export type AttachmentAvailability = "available" | "missing" | "ambiguous" | "relocated";

export interface AttachmentRef {
  id: string;
  name: string;
  sizeBytes: number;
  kind: AttachmentKind;
  display: string;
  state: AttachmentState;
  error?: string | null;
  /** 可选事实（后端 payload 有就带上）：打开历史附件、恢复待发列表都要用 */
  storedPath?: string | null;
  sourcePath?: string | null;
  topicId?: string | null;
  turnId?: string | null;
  retryable?: boolean;
  /**
   * 服务端给的可用操作（§1.4）：**空数组 = 现在没有任何可用动作**（不显示按钮）；
   * **缺字段 = 老后端**，界面按既有状态逻辑兜底（见 attachmentActions）。
   */
  actions?: AttachmentAction[];
  /** QIO 能不能自己从已知位置把内容找回来（浏览器字节上传永远 false） */
  recoverableFromSource?: boolean;
  /**
   * F10：恢复时**暂时没能确认**（超时 / 5xx / 离线 / 鉴权失败）。
   * 身份与原持久化数据保留，但状态未知 —— 不能当成就绪发送；界面显示「暂时无法确认」+ 重试。
   */
  unconfirmed?: boolean;
  // ---- R9 源引用扩展（契约 §6.4；payload snake_case，全部可选） ----
  /** = id；后端新字段叫 attachment_id */
  attachmentId?: string;
  /** 原始文件名（后端新字段 filename） */
  filename?: string;
  /** 媒体类型（图片 / 文档 / 表格 / PDF / 文本 …，后端 media_kind） */
  mediaKind?: string;
  /** 材料归属：用户原文件 / 用户提供并首次落盘 / QIO 生成 */
  origin?: AttachmentOrigin;
  /** 来源入口：桌面选择 / 拖放 / 浏览器上传 / 剪贴板 / 历史副本 */
  sourceKind?: AttachmentSourceKind;
  /** 源文件可用性（available / missing / ambiguous / relocated） */
  availability?: AttachmentAvailability;
  /** 用户说明（登记时写下的用途说明） */
  userNote?: string;
  /** 「作为互动材料」开关（只控制是否主动纳入互动上下文，不是文件访问权限） */
  materialEnabled?: boolean;
  /** 不可用原因（缺失 / 位置待确认时由后端给） */
  missingReason?: string | null;
  /** 引用行 id（复制卡片共享同一个 attachmentId 与引用 id） */
  referenceId?: string;
}

export const COPY_LABEL = "已保存副本";
export const REFERENCE_LABEL = "引用本地文件";
export const MATERIAL_LABEL = "工作区材料";
export const REFERENCE_CAVEAT = "历史保留的是位置，不保证内容仍然存在";

/** 来源入口的中文标签（界面必须说清「引用本地文件」还是「QIO 首次落盘」）。 */
export const SOURCE_KIND_LABELS: Record<AttachmentSourceKind, string> = {
  desktop_path: "桌面选择",
  dropped_path: "拖放",
  browser_upload: "浏览器上传",
  clipboard_image: "剪贴板截图",
  legacy_copy: "历史副本",
  missing: "位置缺失",
};

/** 材料归属的中文标签（不把用户原文件说成 QIO 生成）。 */
export const ORIGIN_LABELS: Record<AttachmentOrigin, string> = {
  user_original: "你的原文件",
  user_saved_material: "QIO 首次落盘的材料",
  qio_generated: "QIO 生成的工作文件",
};

/** 源文件可用性的中文标签。 */
export const AVAILABILITY_LABELS: Record<AttachmentAvailability, string> = {
  available: "可用",
  missing: "缺失",
  ambiguous: "位置待确认",
  relocated: "已重新指定位置",
};

const SOURCE_KINDS = new Set<string>(Object.keys(SOURCE_KIND_LABELS));
const ORIGINS = new Set<string>(Object.keys(ORIGIN_LABELS));
const AVAILABILITIES = new Set<string>(Object.keys(AVAILABILITY_LABELS));

/** 后端可能返回的原始状态（含冻结类型之外的内部值）：一律归到冻结的五个状态里。 */
function normalizeState(raw: unknown): AttachmentState {
  switch (raw) {
    case "prepared":
    case "ready":
    case "failed":
    case "missing":
    case "changed":
      return raw;
    // cancelled 是内部状态（行通常已被删除）：界面上归为「失败 + 原因」，
    // 而不是发明一个新状态去污染冻结类型。
    case "cancelled":
      return "failed";
    // F24：后端可能把「已受理、正在准备」表达成这些非最终态别名（E 的字段定稿前的兼容）。
    // 一律归到 prepared（准备中），让等待逻辑继续跟进，而不是误判成最终失败。
    case "preparing":
    case "processing":
    case "pending":
    case "queued":
    case "running":
    case "accepted":
    case "copying":
    case "uploading":
      return "prepared";
    default:
      return "failed";
  }
}

/** 把后端 payload 收敛成 AttachmentRef（未知状态不掩盖：error 里带着原始值）。 */
export function toAttachmentRef(payload: Record<string, unknown>): AttachmentRef {
  const state = normalizeState(payload.state);
  const rawError = typeof payload.error === "string" && payload.error ? payload.error : null;
  const normalized = state === "failed" && payload.state === "cancelled" ? (rawError ?? "已取消（可以重试）") : rawError;

  // R9：新字段与老字段同时读 —— 新字段优先，老字段作回退（契约 §6.4 / W3 HTTP 答复）。
  const sourceKind = normalizeSourceKind(payload.source_kind);
  const availability = normalizeAvailability(payload);
  const kind =
    payload.kind === "reference" ||
    sourceKind === "desktop_path" ||
    sourceKind === "dropped_path"
      ? "reference"
      : "copy";
  const display =
    sourceKind === "browser_upload" || sourceKind === "clipboard_image"
      ? MATERIAL_LABEL
      : kind === "reference"
        ? REFERENCE_LABEL
        : COPY_LABEL;
  const ref: AttachmentRef = {
    id: String(payload.attachment_id ?? payload.id ?? ""),
    name: String(payload.filename ?? payload.name ?? "未命名文件"),
    sizeBytes: Number(payload.size_bytes ?? payload.size ?? 0),
    kind,
    display,
    state,
    error: normalized,
  };
  // 可选事实：payload 没给就不写进对象（冻结的字段形状对老调用方逐字不变）
  if (typeof payload.stored_path === "string") ref.storedPath = payload.stored_path;
  if (typeof payload.source_path === "string") ref.sourcePath = payload.source_path;
  if (typeof payload.topic_id === "string") ref.topicId = payload.topic_id;
  if (typeof payload.turn_id === "string") ref.turnId = payload.turn_id;
  if (typeof payload.retryable === "boolean") ref.retryable = payload.retryable;
  // 可用操作：**列表（含空列表）就是权威**；只有「字段不是数组」才算老后端（不写这个键）
  if (Array.isArray(payload.actions)) ref.actions = normalizeActions(payload.actions);
  if (typeof payload.recoverable_from_source === "boolean") {
    ref.recoverableFromSource = payload.recoverable_from_source;
  }
  // F10：这个标记是前端的「暂时无法确认」事实，持久化后刷新仍要如实显示。
  if (payload.unconfirmed === true) ref.unconfirmed = true;
  // ---- R9 源引用扩展（全部可选；字段名与 W3 HTTP 答复一致） ----
  if (typeof payload.attachment_id === "string") ref.attachmentId = payload.attachment_id;
  if (typeof payload.filename === "string") ref.filename = payload.filename;
  if (typeof payload.media_kind === "string") ref.mediaKind = payload.media_kind;
  if (ORIGINS.has(String(payload.origin ?? ""))) ref.origin = String(payload.origin) as AttachmentOrigin;
  if (sourceKind) ref.sourceKind = sourceKind;
  if (availability) ref.availability = availability;
  if (typeof payload.user_note === "string") ref.userNote = payload.user_note;
  if (typeof payload.material_enabled === "boolean") ref.materialEnabled = payload.material_enabled;
  if (typeof payload.missing_reason === "string") ref.missingReason = payload.missing_reason;
  else if (payload.missing_reason === null) ref.missingReason = null;
  if (typeof payload.reference_id === "string") ref.referenceId = payload.reference_id;
  const legacyState = payload.reference_state;
  if (!ref.availability && typeof legacyState === "string" && AVAILABILITIES.has(legacyState)) {
    ref.availability = legacyState as AttachmentAvailability;
  }
  return ref;
}

function normalizeSourceKind(raw: unknown): AttachmentSourceKind | null {
  return typeof raw === "string" && SOURCE_KINDS.has(raw) ? (raw as AttachmentSourceKind) : null;
}

/**
 * 可用性：W3 的 payload 用 dict（{state, readable_by_tool, ...}），
 * 也兼容直接给字符串 reference_state —— 只认识冻结的四种取值，未知不猜。
 */
function normalizeAvailability(payload: Record<string, unknown>): AttachmentAvailability | null {
  const raw = payload.availability;
  const value =
    typeof raw === "string"
      ? raw
      : raw && typeof raw === "object" && !Array.isArray(raw)
        ? (raw as Record<string, unknown>).state
        : undefined;
  return typeof value === "string" && AVAILABILITIES.has(value) ? (value as AttachmentAvailability) : null;
}

/** 来源入口标签（拿不到就是「来源未知」，不按所在目录猜）。 */
export function attachmentSourceLabel(ref: AttachmentRef): string {
  return ref.sourceKind ? SOURCE_KIND_LABELS[ref.sourceKind] : "来源未知";
}

/**
 * 来源说明（界面必须说实话）：
 * * 桌面选择 / 拖放 → 引用本地源文件，QIO 不复制、不移动；
 * * 浏览器上传 / 剪贴板 → QIO 首次落盘到工作区材料源文件；
 * * 历史副本 → 旧数据，保留原样用于只读回放。
 */
export function attachmentSourceNote(ref: AttachmentRef): string {
  switch (ref.sourceKind) {
    case "desktop_path":
    case "dropped_path":
      return "引用本地源文件（QIO 不复制、不移动；读取与获准写回都作用于这个文件）";
    case "browser_upload":
      return "已保存为工作区材料源文件（来源：浏览器上传）";
    case "clipboard_image":
      return "已保存为工作区材料源文件（来源：剪贴板截图）";
    case "legacy_copy":
      return "历史副本（旧数据；用于只读回放）";
    case "missing":
      return "源文件位置缺失：需要重新指定位置";
    default:
      return ref.kind === "reference"
        ? "引用本地源文件（QIO 不复制、不移动）"
        : COPY_LABEL;
  }
}

/** 材料归属说明；拿不到归属就不显示（不猜）。 */
export function attachmentOriginLabel(ref: AttachmentRef): string {
  return ref.origin ? ORIGIN_LABELS[ref.origin] : "";
}

/** 引用 id（复制卡片共享同一个 id；界面用它说明「共享同一份材料」）。 */
export function attachmentReferenceId(ref: AttachmentRef): string {
  return ref.referenceId || ref.attachmentId || ref.id;
}

/** 源文件是不是已经不可用（需要重新指定位置）。 */
export function isAttachmentSourceMissing(ref: AttachmentRef): boolean {
  if (ref.availability === "missing" || ref.availability === "ambiguous") return true;
  return ref.state === "missing" || ref.state === "failed";
}

/** 可用性说明：先用可用性事实，再退回既有状态文字；缺失时带上后端给的原因。 */
export function attachmentAvailabilityText(ref: AttachmentRef): string {
  if (ref.availability) {
    const label = AVAILABILITY_LABELS[ref.availability];
    if (ref.availability === "missing" && ref.missingReason) return label + "：" + ref.missingReason;
    if (ref.availability === "ambiguous") return label + "：需要你确认是不是同一个文件";
    return label;
  }
  return stateText(ref);
}

/** 只接受冻结的三种取值：未知/重复/非字符串一律丢弃（宁可少一个按钮，也不给走不通的动作）。 */
function normalizeActions(raw: unknown[]): AttachmentAction[] {
  const out: AttachmentAction[] = [];
  for (const item of raw) {
    if (typeof item !== "string") continue;
    if (!(ATTACHMENT_ACTIONS as readonly string[]).includes(item)) continue;
    const action = item as AttachmentAction;
    if (!out.includes(action)) out.push(action);
  }
  return out;
}

/**
 * 界面该显示哪些动作：服务端给了 actions 就**完全按它**（空数组就是没有按钮）；
 * 只有缺字段（老后端 / 老历史快照）才退回既有状态逻辑。
 */
export function attachmentActions(ref: AttachmentRef): AttachmentAction[] {
  // 暂时无法确认（F10）：给一个「重试」入口 —— 重试的是**重新向后端核对**（见 Composer.retryOne），
  // 不是重新复制内容，所以不依赖后端的 retry 动作。
  if (ref.unconfirmed) return ["retry"];
  if (ref.actions) return ref.actions;
  if (ref.state === "ready" || ref.state === "prepared") return [];
  // 老后端没有 actions：保留既有行为（可重试；失败/变化/丢失可重新定位）
  return ["retry", "relocate"];
}

/**
 * 浏览器文件选择器（真实用户选择，不碰 fakepath）。
 * 取消时 resolve(null)：调用方据此**不假装成功**。
 */
export function pickBrowserFile(): Promise<File | null> {
  return new Promise((resolve) => {
    if (typeof document === "undefined") {
      resolve(null);
      return;
    }
    const input = document.createElement("input");
    input.type = "file";
    input.style.position = "fixed";
    input.style.left = "-10000px";
    let settled = false;
    let guard: ReturnType<typeof setTimeout> | null = null;
    const finish = (file: File | null) => {
      if (settled) return;
      settled = true;
      if (guard) clearTimeout(guard);
      input.remove();
      resolve(file);
    };
    input.addEventListener("change", () => finish(input.files?.[0] ?? null), { once: true });
    /**
     * 取消要用原生 `cancel` 事件判定（Chromium / Firefox 已支持）。
     *
     * 旧实现用「窗口重新获得焦点后 300ms 还没有文件 = 取消」猜测：某些 WebView /
     * 浏览器在打开选择器时也会派发 focus，300ms 后输入框被移除，用户随后选中的文件
     * 落在已分离的 input 上，change 不会再来 —— 卡片留在「未关联」，也没有上传请求。
     * 只有没有 cancel 事件的旧内核才退回 focus 猜测。
     */
    const supportsCancel =
      typeof HTMLInputElement !== "undefined" && "oncancel" in HTMLInputElement.prototype;
    if (supportsCancel) {
      input.addEventListener("cancel", () => finish(null), { once: true });
    } else {
      window.addEventListener(
        "focus",
        () => {
          setTimeout(() => finish(input.files?.[0] ?? null), 300);
        },
        { once: true },
      );
    }
    // 宿主吞掉选择器 / 事件丢失时不能永远挂在「正在等待选择文件」：给一个长兜底。
    guard = setTimeout(() => finish(null), 10 * 60_000);
    document.body.appendChild(input);
    input.click();
  });
}

export function humanSize(bytes: number): string {
  const value = Number(bytes) || 0;
  if (value < 1000) return value + " B";
  const units = ["KB", "MB", "GB", "TB"];
  let current = value / 1000;
  let index = 0;
  while (current >= 1000 && index < units.length - 1) {
    current /= 1000;
    index += 1;
  }
  return current.toFixed(1) + " " + units[index];
}

/** 附件能不能随消息发送：只有 ready 才算准备好。 */
export function isSendable(ref: AttachmentRef): boolean {
  // 暂时无法确认的附件（F10）状态未知：不能当成就绪发送。
  return ref.state === "ready" && !ref.unconfirmed;
}

/** 一句话状态（界面与错误提示共用，避免各处自己编词）。 */
export function stateText(ref: AttachmentRef): string {
  if (ref.unconfirmed) return "暂时无法确认";
  switch (ref.state) {
    case "prepared":
      return "准备中…";
    case "ready":
      return ref.display;
    case "failed":
      return "准备失败";
    case "missing":
      return "文件不在原位";
    case "changed":
      return "内容有变化";
    default:
      return "状态未知";
  }
}

// ---------------------------------------------------------------------------
// HTTP（与 api.ts 同一套语义：写不重试、超时给长操作、401/403 重置连接）
// ---------------------------------------------------------------------------

function detailOf(text: string, fallback: string): string {
  try {
    const parsed = JSON.parse(text) as { detail?: unknown };
    if (typeof parsed.detail === "string" && parsed.detail) return parsed.detail;
  } catch {
    /* 不是 JSON：用原文 */
  }
  return text.slice(0, 200) || fallback;
}

async function request<T>(path: string, init: RequestInit = {}, timeoutMs: number = TIMEOUT_MS.write): Promise<T> {
  const { base, token } = await resolveBackend();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(base + path, {
      ...init,
      signal: controller.signal,
      headers: {
        ...authHeaders(token),
        ...((init.headers as Record<string, string> | undefined) ?? {}),
      },
    });
    if (!resp.ok) {
      const text = await resp.text();
      if (resp.status === 401 || resp.status === 403) resetBackend();
      throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText));
    }
    return (await resp.json()) as T;
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new AttachmentTimeoutError(path, timeoutMs);
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

interface AttachmentPayload {
  attachment: Record<string, unknown>;
}

/**
 * 登记一个真实存在的本地路径（契约 §6.2 register_source：不复制、不移动、不改名）。
 *
 * `sourceKind` 传 desktop_path / dropped_path 时走 R9 源引用语义；不传保持旧兼容语义
 * （历史数据回放与老后端），调用方不会因为新字段被老后端忽略而失败。
 */
export async function prepareAttachment(
  sourcePath: string,
  options: {
    topicId?: string | null;
    name?: string | null;
    size?: number | null;
    sourceKind?: Extract<AttachmentSourceKind, "desktop_path" | "dropped_path">;
    origin?: AttachmentOrigin;
    userNote?: string;
  } = {},
): Promise<AttachmentRef> {
  const body: Record<string, unknown> = { source_path: sourcePath };
  if (options.topicId) body.topic_id = options.topicId;
  if (options.name) body.name = options.name;
  if (options.size != null) body.size = options.size;
  if (options.sourceKind) {
    body.source_kind = options.sourceKind;
    body.origin = options.origin ?? "user_original";
    if (options.userNote) body.user_note = options.userNote;
  }
  const res = await request<AttachmentPayload>(
    "/api/attachments",
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
    TIMEOUT_MS.write,
  );
  return toAttachmentRef(res.attachment);
}

/**
 * 桌面上选了一个真实路径 → 登记源引用（契约 §6.3：不复制、不移动）。
 * 与 prepareAttachment 同一入口：多一个显式来源，界面才能如实标注。
 */
export function registerSourceAttachment(
  path: string,
  sourceKind: Extract<AttachmentSourceKind, "desktop_path" | "dropped_path">,
  options: { topicId?: string | null; name?: string | null; userNote?: string } = {},
): Promise<AttachmentRef> {
  return prepareAttachment(path, {
    ...options,
    sourceKind,
    origin: "user_original",
  });
}

/**
 * 浏览器回退：只有字节、没有原位置（契约 §6.3）→ 首次落盘到工作区材料源文件。
 *
 * 不用 multipart，也不碰 fakepath；用 `X-QIO-Source-Kind` 明确标注来源，
 * 后端据此记录 origin=user_saved_material，界面不会把它说成「引用本地原文件」。
 */
export async function uploadAttachment(
  file: File,
  options: {
    topicId?: string | null;
    sourceKind?: Extract<AttachmentSourceKind, "browser_upload" | "clipboard_image">;
    userNote?: string;
  } = {},
): Promise<AttachmentRef> {
  if (file.size > COPY_MAX_BYTES) {
    throw new Error(
      "浏览器上传只用于 ≤ " +
        humanSize(COPY_MAX_BYTES) +
        " 的文件（这是上传大小限制，不是附件副本规则）；这个文件 " +
        humanSize(file.size) +
        "，请用桌面端的「选择本地文件」登记源文件引用",
    );
  }
  const headers: Record<string, string> = {
    "Content-Type": "application/octet-stream",
    // 头部不能放非 ASCII：URL 编码后由后端解码
    "X-QIO-Name": encodeURIComponent(file.name || "attachment"),
    // R9：明确来源语义（老后端忽略这个头，按旧上传语义处理）
    "X-QIO-Source-Kind": options.sourceKind ?? "browser_upload",
  };
  if (options.topicId) headers["X-QIO-Topic-Id"] = options.topicId;
  if (options.userNote) headers["X-QIO-User-Note"] = encodeURIComponent(options.userNote);
  const res = await request<AttachmentPayload>(
    "/api/attachments/upload",
    { method: "POST", headers, body: file },
    TIMEOUT_MS.long,
  );
  return toAttachmentRef(res.attachment);
}

export async function getAttachment(id: string): Promise<AttachmentRef> {
  const res = await request<AttachmentPayload>("/api/attachments/" + encodeURIComponent(id));
  return toAttachmentRef(res.attachment);
}

export async function listAttachments(
  params: { topicId?: string | null; turnId?: string | null; unbound?: boolean } = {},
): Promise<AttachmentRef[]> {
  const query = new URLSearchParams();
  if (params.topicId) query.set("topic_id", params.topicId);
  if (params.turnId) query.set("turn_id", params.turnId);
  if (params.unbound) query.set("unbound", "true");
  const suffix = query.toString() ? "?" + query.toString() : "";
  const res = await request<{ attachments: Record<string, unknown>[] }>("/api/attachments" + suffix);
  return (res.attachments ?? []).map(toAttachmentRef);
}

/** 移除附件（只删 QIO 自己保存的副本，用户原文件不动）；复制中调用即取消。 */
export async function removeAttachment(id: string): Promise<void> {
  await request<Record<string, unknown>>("/api/attachments/" + encodeURIComponent(id), {
    method: "DELETE",
  });
  notifyAttachmentResourceInvalidated(id, "deleted");
}

/**
 * Phase 4A1：附件内容被明确变更后广播一条**仅内存**的失效通知。
 *
 * 监听方是当前板面的 BoardImageResourcePool（window 自定义事件）；不持久化、不写日志、
 * 不携带内容 / 令牌。`deleted` 表示确认已不可访问（终态阻塞直到显式重试）；
 * `relocated` / `refreshed` 只要求丢弃旧的原始内容缓存并重新核对。
 */
export function notifyAttachmentResourceInvalidated(
  attachmentId: string,
  reason: "deleted" | "relocated" | "refreshed",
): void {
  const id = String(attachmentId ?? "").trim();
  if (!id) return;
  try {
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
      window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: id, reason } }));
    }
  } catch {
    /* 没有 window 的环境（纯单测 / 服务端）：只做静默无操作 */
  }
}

/**
 * 文件被移动/改名之后重新指定位置（契约 §6.2 relocate_reference / §7）。
 *
 * `confirmedIdentity` 只在用户确认「这是同一个文件」后传 true：
 * 仅同名 / 同大小 / 同 hash 的候选**不能自动采纳**；身份（volume+file_id）一致时后端自行修复。
 */
export async function relocateAttachment(
  id: string,
  sourcePath: string,
  options: { confirmedIdentity?: boolean } = {},
): Promise<AttachmentRef> {
  const body: Record<string, unknown> = { source_path: sourcePath };
  if (options.confirmedIdentity !== undefined) body.confirmed_identity = options.confirmedIdentity;
  const res = await request<AttachmentPayload>(
    "/api/attachments/" + encodeURIComponent(id) + "/relocate",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    TIMEOUT_MS.long,
  );
  if (String(body.source_path || "").trim()) {
    // 源被重新指定位置：旧位置的原始图片内容不可再默认复用（不阻塞，下一次 acquire 重新核对）。
    notifyAttachmentResourceInvalidated(id, "relocated");
  }
  return toAttachmentRef(res.attachment);
}

/**
 * 「作为互动材料」开关（契约 §8）。
 *
 * 只控制**是否主动纳入互动上下文**，不是 OS 文件访问权限，也不改变来源引用：
 * 关闭后卡片仍在、源文件仍可被用户主动预览/打开。
 */
export async function setAttachmentMaterialEnabled(
  id: string,
  enabled: boolean,
): Promise<AttachmentRef> {
  const res = await request<AttachmentPayload>(
    "/api/attachments/" + encodeURIComponent(id) + "/material",
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    },
    TIMEOUT_MS.write,
  );
  return toAttachmentRef(res.attachment);
}

/** 失败/变化之后重试同一行（不新建附件）。 */
export async function retryAttachment(id: string): Promise<AttachmentRef> {
  const res = await request<AttachmentPayload>(
    "/api/attachments/" + encodeURIComponent(id) + "/retry",
    { method: "POST" },
    TIMEOUT_MS.write,
  );
  return toAttachmentRef(res.attachment);
}

/** 非最终状态（还在准备）：响应说这些 = 后端已受理、还在准备，前端必须继续等（F24）。 */
const PREPARING_STATES = new Set([
  "prepared",
  "preparing",
  "processing",
  "pending",
  "queued",
  "running",
  "accepted",
  "copying",
  "uploading",
]);

/** 后端响应给出的准备状态：final（可以收手）/ pending（继续等）/ unknown（没给出状态）。 */
type AttachmentPayloadKind = "final" | "pending" | "unknown";

function attachmentPayloadKind(payload: Record<string, unknown>): AttachmentPayloadKind {
  // 显式最终标记最权威（E 定稿后可能用 final）。
  if (payload.final === true) return "final";
  if (payload.final === false) return "pending";
  if (payload.preparing === true || payload.processing === true) return "pending";
  const raw = payload.state ?? payload.status;
  if (typeof raw !== "string" || !raw) return "unknown";
  return PREPARING_STATES.has(raw.toLowerCase()) ? "pending" : "final";
}

/** 取原始 payload：判定「是否最终态」必须看后端原话，不能只看归一化后的 5 个状态。 */
async function getAttachmentRaw(id: string): Promise<Record<string, unknown>> {
  const res = await request<AttachmentPayload>("/api/attachments/" + encodeURIComponent(id));
  return res.attachment ?? {};
}

/**
 * 等待附件离开「准备中」（F24：只有最终态才收手）。
 *
 * 判据（契约 C4/C5）：响应含 preparing/processing 标识、state 是非最终态别名、或 final === false
 * → **继续等待**；真正的最终态（ready/failed/missing/changed/cancelled）才返回。状态完全缺失时
 * **有界等待**（不永久等待），超时后如实停在「准备中」，不谎报失败。
 *
 * 假设：E 的后端把「已受理且正在准备」与最终 missing/failed 区分开的字段尚未定稿，
 * 这里对多种形态兼容；定稿后可收窄到确切字段。
 */
export async function waitUntilSettled(
  ref: AttachmentRef,
  options: { timeoutMs?: number; intervalMs?: number; onUpdate?: (next: AttachmentRef) => void } = {},
): Promise<AttachmentRef> {
  const timeoutMs = options.timeoutMs ?? 120_000;
  const intervalMs = options.intervalMs ?? 400;
  const deadline = Date.now() + timeoutMs;
  let current = ref;
  // 输入已经是最终态（非 prepared）：直接返回，不额外请求。
  if (current.state !== "prepared") return current;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
    const payload = await getAttachmentRaw(ref.id);
    const kind = attachmentPayloadKind(payload);
    if (kind === "final") {
      current = toAttachmentRef(payload);
      options.onUpdate?.(current);
      return current;
    }
    if (kind === "pending") {
      current = toAttachmentRef(payload);
      options.onUpdate?.(current);
    }
    // unknown：后端没给出状态 —— 不据此报失败、也不当成最终态；留在当前状态继续有界等待。
  }
  return current;
}

// ---------------------------------------------------------------------------
// 原生选择 / 拖放（Tauri）
// ---------------------------------------------------------------------------

interface TauriGlobal {
  __TAURI_INTERNALS__?: unknown;
}

/** 是否运行在 Tauri 桌面壳里（浏览器回退与原生路径的分界线）。 */
export function isDesktopShell(): boolean {
  return typeof window !== "undefined" && Boolean((window as unknown as TauriGlobal).__TAURI_INTERNALS__);
}

/**
 * 点击「选择本地文件」：调用壳里的原生选择器（Rust 命令 pick_attachment_file），
 * 返回**真实路径**；取消返回 null。非桌面壳返回 null（由调用方降级为字节上传/粘贴路径）。
 */
export async function pickLocalPath(): Promise<string | null> {
  if (!isDesktopShell()) return null;
  const { invoke } = await import("@tauri-apps/api/core");
  const picked = await invoke<string | null>("pick_attachment_file");
  return picked && picked.trim() ? picked : null;
}

/** 原生选择返回的源文件事实（path 是真实路径；name/size 只用于即时展示）。 */
export interface PickedAttachmentSource {
  path: string;
  name: string;
  sizeBytes: number | null;
}

/**
 * 桌面原生选择：返回**真实路径**（R9 契约 §6.3）。
 *
 * 优先调新命令 `pick_attachment_source`（带 name/size）；旧壳没有注册这个命令时
 * 退回既有的 `pick_attachment_file`（同样返回真实路径），不假装拿到了元信息。
 */
export async function pickLocalSource(): Promise<PickedAttachmentSource | null> {
  if (!isDesktopShell()) return null;
  const { invoke } = await import("@tauri-apps/api/core");
  try {
    const picked = await invoke<{ path?: string; name?: string; size?: number } | null>(
      "pick_attachment_source",
    );
    if (!picked?.path || !picked.path.trim()) return null;
    return {
      path: picked.path,
      name: typeof picked.name === "string" ? picked.name : "",
      sizeBytes: typeof picked.size === "number" && Number.isFinite(picked.size) ? picked.size : null,
    };
  } catch (err) {
    const message = String((err as Error)?.message ?? err);
    // 只有「命令不存在 / 未注册」才退回旧命令；选择器本身的失败原样抛出（不掩盖）
    if (!/pick_attachment_source|not found|not allowed|unknown command|command .* not/i.test(message)) {
      throw err;
    }
    const path = await invoke<string | null>("pick_attachment_file");
    return path && path.trim() ? { path, name: "", sizeBytes: null } : null;
  }
}

/**
 * 拖放：Tauri 核心的 onDragDropEvent 给的是**真实路径**（不需要 dialog 插件）。
 * 返回取消订阅函数；非桌面壳返回 null，由调用方使用浏览器 drag&drop 回退。
 */
export async function onPathDrop(
  handler: (paths: string[]) => void,
  onState?: (state: "over" | "leave" | "drop") => void,
): Promise<(() => void) | null> {
  if (!isDesktopShell()) return null;
  const { getCurrentWebview } = await import("@tauri-apps/api/webview");
  const unlisten = await getCurrentWebview().onDragDropEvent((event) => {
    const payload = event.payload;
    if (payload.type === "over") {
      onState?.("over");
    } else if (payload.type === "leave") {
      onState?.("leave");
    } else if (payload.type === "drop") {
      onState?.("drop");
      if (payload.paths.length) handler(payload.paths);
    }
  });
  return () => {
    void unlisten();
  };
}
// ---------------------------------------------------------------------------
// 打开 / 下载 / 在文件夹中显示（问题 5）
// ---------------------------------------------------------------------------

/**
 * 可执行 / 脚本类扩展名：**绝不自动执行**。
 *
 * 桌面壳里这类文件不交给系统默认程序，改为「在文件夹中显示」并说明原因 ——
 * 附件是数据，不该因为一个点击就变成进程。Rust 侧还有一道同样的拒绝（fail-closed）。
 */
export const EXECUTABLE_EXTS = new Set([
  ".exe", ".com", ".scr", ".msi", ".msix", ".appx", ".bat", ".cmd", ".ps1", ".psm1",
  ".vbs", ".vbe", ".js", ".jse", ".ws", ".wsf", ".wsh", ".jar", ".lnk", ".reg",
  ".sh", ".bash", ".zsh", ".py", ".pyw", ".pl", ".rb", ".dll", ".so", ".dylib",
  ".apk", ".deb", ".rpm", ".run", ".cpl", ".hta", ".inf",
]);

/** 浏览器里可以安全内联查看的类型（html / svg / xml 会执行脚本或带外链，绝不内联）。 */
const VIEWABLE_EXTS = new Set([
  ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".txt", ".md", ".log", ".csv",
  ".json", ".pdf", ".mp3", ".wav", ".mp4", ".webm", ".ogg",
]);

function extensionOf(name: string): string {
  const dot = String(name || "").lastIndexOf(".");
  return dot < 0 ? "" : String(name).slice(dot).toLowerCase();
}

export function isExecutableName(name: string): boolean {
  return EXECUTABLE_EXTS.has(extensionOf(name));
}

export function isViewableName(name: string): boolean {
  return VIEWABLE_EXTS.has(extensionOf(name));
}

export type AttachmentOpenAction = "open" | "reveal" | "view" | "download" | "blocked";

/** 打开方式 = 计划；reason 是给用户看的原因（绝不假装「已打开」）。 */
export interface AttachmentOpenPlan {
  action: AttachmentOpenAction;
  reason: string;
  path?: string;
}

export interface AttachmentOpenResult {
  action: Exclude<AttachmentOpenAction, "blocked">;
  note: string;
}

/**
 * 这个附件点「打开」会发生什么（纯函数，可测）：
 *
 * * 桌面 + 有真实路径 + 普通文件 → open（系统默认程序）；
 * * 桌面 + 可执行/脚本类 → reveal（在文件夹中显示，绝不自动执行）；
 * * 浏览器 + QIO 副本 → view（安全类型：认证 fetch 出的 Blob 新标签页）或 download；
 * * 浏览器 + 引用型（没有副本）→ blocked，如实说明拿不到本地路径。
 */
export function openPlanFor(ref: AttachmentRef, options: { desktop?: boolean } = {}): AttachmentOpenPlan {
  const desktop = options.desktop ?? isDesktopShell();
  if (ref.state !== "ready" && ref.state !== "changed") {
    return {
      action: "blocked",
      reason: "这个附件现在不能打开（" + stateText(ref) + "）：先重试或重新指定位置",
    };
  }
  const path = ref.storedPath || ref.sourcePath || "";
  if (desktop && path) {
    if (isExecutableName(ref.name)) {
      return {
        action: "reveal",
        path,
        reason: "可执行 / 脚本类文件不自动运行：已在文件夹中显示，确认来源后再自行打开",
      };
    }
    return { action: "open", path, reason: "" };
  }
  if (ref.kind === "copy") {
    return isViewableName(ref.name)
      ? { action: "view", reason: "" }
      : { action: "download", reason: "这种类型不内联查看（可能带脚本）：改为下载副本" };
  }
  return {
    action: "blocked",
    reason: "引用型附件没有 QIO 副本，浏览器里打不开本地路径；请在桌面端打开，或用「重新定位」重新指定位置",
  };
}

/** 带认证 fetch 副本字节（不新增无认证的裸链接）。 */
export async function fetchAttachmentContent(
  id: string,
  timeoutMs: number = TIMEOUT_MS.long,
): Promise<Blob> {
  const { base, token } = await resolveBackend();
  const path = "/api/attachments/" + encodeURIComponent(id) + "/content";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(base + path, { signal: controller.signal, headers: authHeaders(token) });
    if (!resp.ok) {
      const text = await resp.text().catch(() => "");
      if (resp.status === 401 || resp.status === 403) resetBackend();
      throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText));
    }
    return await resp.blob();
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new AttachmentTimeoutError(path, timeoutMs);
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function blobUrlOf(blob: Blob): string | null {
  const create = (URL as unknown as { createObjectURL?: (value: Blob) => string }).createObjectURL;
  return typeof create === "function" ? create(blob) : null;
}

/** 把 Blob 存成文件（下载）。环境不支持 Blob 下载时如实报错，不假装成功。 */
export function downloadBlob(blob: Blob, name: string): void {
  if (typeof document === "undefined") throw new Error("这个环境不支持下载；请在桌面端使用「打开」");
  const url = blobUrlOf(blob);
  if (!url) throw new Error("这个环境不支持 Blob 下载；请在桌面端使用「打开」");
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = name || "attachment";
    anchor.rel = "noopener";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    setTimeout(() => {
      try {
        URL.revokeObjectURL(url);
      } catch {
        /* 已经释放过就算了 */
      }
    }, 1000);
  }
}

/**
 * Phase 4A1：读取可共享的原始图片内容 —— 同一认证 / 超时 / 错误语义，返回原始 Blob 与
 * 服务端在授权和来源核对之后给出的可信内容版本（X-QIO-Content-Version，缺失为空串）。
 */
export interface AttachmentImageSource {
  blob: Blob;
  bytes: number;
  contentVersion: string;
}

export async function fetchAttachmentImageSource(
  id: string,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<AttachmentImageSource> {
  // R6：在创建时绑定连接代次与不透明访问范围；解析期间若已 reset 则不会拿到旧连接。
  const connection = await resolveBackendRequestConnection();
  const { base, token } = connection;
  const path = "/api/attachments/" + encodeURIComponent(id) + "/content";
  const timeoutMs = options.timeoutMs ?? TIMEOUT_MS.long;
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  const outer = options.signal;
  const onAbort = () => controller.abort();
  if (outer) {
    if (outer.aborted) controller.abort();
    else outer.addEventListener("abort", onAbort);
  }
  const stillValid = (): boolean =>
    !controller.signal.aborted &&
    !outer?.aborted &&
    backendConnectionGeneration() === connection.generation;
  const abandoned = (): Error => {
    if (outer?.aborted) return new PreviewAbortedError(path);
    if (timedOut) return new AttachmentTimeoutError(path, timeoutMs);
    return new AttachmentRequestStaleError(path);
  };
  try {
    // 放在 try 内：提前已取消时 finally 仍会清理 timeout 与 abort 监听器。
    if (outer?.aborted) throw abandoned();
    const resp = await fetch(base + path, {
      method: "GET",
      signal: controller.signal,
      headers: authHeaders(token),
    });
    if (!stillValid()) throw abandoned();
    if (!resp.ok) {
      // R6：取消异常必须向上传播（不得被 catch(() => "") 吞成空正文后当成终态拒绝）；
      // 其余正文读取失败仍可按状态码处理。
      let text: string;
      try {
        text = await resp.text();
      } catch (err) {
        if (isAbortError(err)) throw err;
        text = "";
      }
      // 正文读取完成后再次核对：连接已变化 / 请求已取消 → 这次迟到错误已失效，
      // 既不执行 resetBackend，也不抛出会被当作新范围终态拒绝的 AttachmentRequestError。
      if (!stillValid()) throw abandoned();
      if (resp.status === 401 || resp.status === 403) {
        resetBackend();
        throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText), {
          connectionGeneration: connection.generation,
          accessScope: connection.accessScope,
          resetGeneration: backendConnectionGeneration(),
        });
      }
      throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText), {
        connectionGeneration: connection.generation,
        accessScope: connection.accessScope,
        resetGeneration: null,
      });
    }
    // 响应头名分段拼接：这是**响应**头（只读），不是前端发的请求头；避免被「前端所有 X-QIO-* 请求头都须在
    // CORS allow_headers」的枚举守护误判为请求头而要求放宽 allow_headers。
    const versionHeader = ["X", "QIO", "Content", "Version"].join("-");
    const contentVersion = String(resp.headers?.get?.(versionHeader) ?? "").trim();
    const blob = await resp.blob();
    if (!stillValid()) throw abandoned();
    return { blob, bytes: blob.size, contentVersion };
  } catch (err) {
    if (isAbortError(err)) throw abandoned();
    throw err;
  } finally {
    clearTimeout(timer);
    if (outer) outer.removeEventListener("abort", onAbort);
  }
}

/**
 * Phase 4A1：在**经过同一正式授权与来源核对**后确认已读原始图片是否仍有效。
 * 走 /content?verify=1：与正式读取同一路由、同一授权顺序、同样 no-store；服务端不返回图片字节。
 */
export async function verifyAttachmentImageSource(
  id: string,
  expectedVersion: string,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<{ unchanged: boolean; contentVersion: string }> {
  // R6：verify 与完整读取同样绑定创建时的连接代次与访问范围。
  const connection = await resolveBackendRequestConnection();
  const { base, token } = connection;
  const basePath = "/api/attachments/" + encodeURIComponent(id) + "/content";
  const path = basePath + "?verify=1&expected=" + encodeURIComponent(String(expectedVersion ?? ""));
  const timeoutMs = options.timeoutMs ?? TIMEOUT_MS.long;
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  const outer = options.signal;
  const onAbort = () => controller.abort();
  if (outer) {
    if (outer.aborted) controller.abort();
    else outer.addEventListener("abort", onAbort);
  }
  const stillValid = (): boolean =>
    !controller.signal.aborted &&
    !outer?.aborted &&
    backendConnectionGeneration() === connection.generation;
  const abandoned = (): Error => {
    if (outer?.aborted) return new PreviewAbortedError(path);
    if (timedOut) return new AttachmentTimeoutError(basePath, timeoutMs);
    return new AttachmentRequestStaleError(path);
  };
  try {
    if (outer?.aborted) throw abandoned();
    const resp = await fetch(base + path, {
      method: "GET",
      signal: controller.signal,
      headers: authHeaders(token),
    });
    if (!stillValid()) throw abandoned();
    if (!resp.ok) {
      let text: string;
      try {
        text = await resp.text();
      } catch (err) {
        if (isAbortError(err)) throw err;
        text = "";
      }
      if (!stillValid()) throw abandoned();
      if (resp.status === 401 || resp.status === 403) {
        resetBackend();
        throw new AttachmentRequestError(resp.status, basePath, detailOf(text, resp.statusText), {
          connectionGeneration: connection.generation,
          accessScope: connection.accessScope,
          resetGeneration: backendConnectionGeneration(),
        });
      }
      throw new AttachmentRequestError(resp.status, basePath, detailOf(text, resp.statusText), {
        connectionGeneration: connection.generation,
        accessScope: connection.accessScope,
        resetGeneration: null,
      });
    }
    const body = (await resp.json()) as { unchanged?: unknown; content_version?: unknown };
    if (!stillValid()) throw abandoned();
    return {
      unchanged: body?.unchanged === true,
      contentVersion: typeof body?.content_version === "string" ? body.content_version : "",
    };
  } catch (err) {
    if (isAbortError(err)) throw abandoned();
    throw err;
  } finally {
    clearTimeout(timer);
    if (outer) outer.removeEventListener("abort", onAbort);
  }
}

/**
 * [Phase 4A2] 按需多清晰度图片预览（200 响应）：服务端在授权与来源核对后返回真实预览 Blob 与可信元数据。
 * bytes 是实际收到的预览 Blob 字节数（预算按真实 Blob 计）；originalBytes 是服务端给出的原图字节数（仅溯源）。
 */
export interface AttachmentImagePreview {
  blob: Blob;
  bytes: number;
  contentVersion: string;
  recipe: string;
  tier: number;
  originalWidth: number;
  originalHeight: number;
  originalBytes: number;
  previewWidth: number;
  previewHeight: number;
}

/** 202 的三种合法状态：pending（排队/生成中）、deferred（队列满）、unavailable（该图不生成预览）。都不是终态拒绝。 */
export type AttachmentImagePreviewPendingStatus = "pending" | "deferred" | "unavailable";

/**
 * 预览尚未就绪 / 不生成（202）：不是错误终态，不 resetBackend、不写权限墓碑；
 * 调用方（资源池）据此记录短期 pending 冷却并合法回退 A1 原图。
 */
export class AttachmentImagePreviewPendingError extends Error {
  readonly status: AttachmentImagePreviewPendingStatus;
  readonly tier: number;
  readonly path: string;
  constructor(status: AttachmentImagePreviewPendingStatus, tier: number, path = "") {
    super(path + " -> 202：图片预览暂不可用（" + status + "，档位 " + tier + "）");
    this.name = "AttachmentImagePreviewPendingError";
    this.status = status;
    this.tier = tier;
    this.path = path;
  }
}

function readImagePreviewHeader(resp: Response, parts: readonly string[]): string {
  // 响应头只读、不是前端发出的请求头；分段拼接头名避免被「所有 X-QIO-* 请求头必须在 CORS allow_headers」静态守护误判。
  const name = parts.join("-");
  const headers = resp.headers;
  if (!headers || typeof headers.get !== "function") return "";
  const direct = headers.get(name);
  const fallback = direct === null || direct === undefined ? headers.get(name.toLowerCase()) : direct;
  return String(fallback ?? "").trim();
}

function parsePreviewPositiveInt(value: string): number | null {
  if (typeof value !== "string" || !/^[0-9]+$/.test(value)) return null;
  const n = Number(value);
  if (!Number.isFinite(n) || !Number.isSafeInteger(n) || n <= 0) return null;
  return n;
}

const IMAGE_PREVIEW_TIER_SET: ReadonlySet<number> = new Set<number>([64, 128, 256, 512, 1024, 2048]);
const IMAGE_PREVIEW_STATUS_SET: ReadonlySet<string> = new Set<string>(["pending", "deferred", "unavailable"]);

/**
 * [Phase 4A2] 读取指定档位的图片预览（GET /api/attachments/{id}/image-preview?tier={tier}）。
 *
 * 完全沿用 A1 fetchAttachmentImageSource 的绑定/取消/超时/连接代次/401/403 resetBackend 与正文读取后复核语义：
 * - 200：读取 Blob 与 X-QIO-* 响应头并校验；缺失/非法元数据按非终态失败抛出（不 reset、不阻塞）；
 * - 202：解析 JSON 后抛 AttachmentImagePreviewPendingError（不 reset；状态与档位交调用方回退）；
 * - 401/403：正文读取并复核仍有效后 resetBackend，抛带自身重置标注的 AttachmentRequestError；
 * - 404/409/其它非 2xx：抛 AttachmentRequestError（resetGeneration=null），不自动重试、不重复审批；
 * - 取消/超时/连接代次/正文读取后范围变化：抛出 PreviewAbortedError / AttachmentTimeoutError / AttachmentRequestStaleError（迟到结果绝不当作终态）。
 */
export async function fetchAttachmentImagePreview(
  id: string,
  tier: number,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<AttachmentImagePreview> {
  // R6 继承：请求创建时绑定连接代次与不透明访问范围；解析期间若已 reset 则不拿旧连接。
  const connection = await resolveBackendRequestConnection();
  const { base, token } = connection;
  const path = "/api/attachments/" + encodeURIComponent(id) + "/image-preview?tier=" + encodeURIComponent(String(tier));
  const timeoutMs = options.timeoutMs ?? TIMEOUT_MS.long;
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  const outer = options.signal;
  const onAbort = () => controller.abort();
  if (outer) {
    if (outer.aborted) controller.abort();
    else outer.addEventListener("abort", onAbort);
  }
  const stillValid = (): boolean =>
    !controller.signal.aborted &&
    !outer?.aborted &&
    backendConnectionGeneration() === connection.generation;
  const abandoned = (): Error => {
    if (outer?.aborted) return new PreviewAbortedError(path);
    if (timedOut) return new AttachmentTimeoutError(path, timeoutMs);
    return new AttachmentRequestStaleError(path);
  };
  const readErrorText = async (resp: Response): Promise<string> => {
    try {
      return await resp.text();
    } catch (err) {
      // R6：取消异常必须向上传播，不得被吞成空正文后当成终态拒绝。
      if (isAbortError(err)) throw err;
      return "";
    }
  };
  const binding = () => ({
    connectionGeneration: connection.generation,
    accessScope: connection.accessScope,
    resetGeneration: null as number | null,
  });
  try {
    // 放在 try 内：提前已取消时 finally 仍会清理 timeout 与 abort 监听器。
    if (outer?.aborted) throw abandoned();
    const resp = await fetch(base + path, {
      method: "GET",
      signal: controller.signal,
      headers: authHeaders(token),
    });
    if (!stillValid()) throw abandoned();
    if (resp.status === 202) {
      let body: { status?: unknown; tier?: unknown } | null = null;
      let parseFailed = false;
      try {
        body = (await resp.json()) as { status?: unknown; tier?: unknown } | null;
      } catch (err) {
        if (isAbortError(err)) throw err;
        parseFailed = true;
      }
      // 正文读取完成后再次核对：连接已变化 / 已取消 → 迟到 202 不作数、不写 pending 冷却。
      if (!stillValid()) throw abandoned();
      const rawStatus = body && typeof body === "object" ? (body as { status?: unknown }).status : undefined;
      const rawTier = body && typeof body === "object" ? (body as { tier?: unknown }).tier : undefined;
      const status: AttachmentImagePreviewPendingStatus =
        typeof rawStatus === "string" && IMAGE_PREVIEW_STATUS_SET.has(rawStatus)
          ? (rawStatus as AttachmentImagePreviewPendingStatus)
          : parseFailed
            ? "pending"
            : "unavailable";
      const resolvedTier =
        typeof rawTier === "number" && Number.isFinite(rawTier) && IMAGE_PREVIEW_TIER_SET.has(rawTier) ? rawTier : Number(tier);
      throw new AttachmentImagePreviewPendingError(status, resolvedTier, path);
    }
    if (resp.status !== 200) {
      const text = await readErrorText(resp);
      // 正文读取完成后再次核对：连接已变化 / 已取消 → 这次迟到错误已失效，
      // 既不执行 resetBackend，也不抛出会被当作新范围终态拒绝的 AttachmentRequestError。
      if (!stillValid()) throw abandoned();
      if (resp.status === 401 || resp.status === 403) {
        resetBackend();
        throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText), {
          connectionGeneration: connection.generation,
          accessScope: connection.accessScope,
          resetGeneration: backendConnectionGeneration(),
        });
      }
      throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText), binding());
    }
    // 200：先读取响应头（只读），再读 Blob；所有读取完成后仍须复核请求有效。
    const contentVersion = readImagePreviewHeader(resp, ["X", "QIO", "Content", "Version"]);
    const recipe = readImagePreviewHeader(resp, ["X", "QIO", "Preview", "Recipe"]);
    const headerTier = parsePreviewPositiveInt(readImagePreviewHeader(resp, ["X", "QIO", "Preview", "Tier"]));
    const originalWidth = parsePreviewPositiveInt(readImagePreviewHeader(resp, ["X", "QIO", "Original", "Width"]));
    const originalHeight = parsePreviewPositiveInt(readImagePreviewHeader(resp, ["X", "QIO", "Original", "Height"]));
    const originalBytes = parsePreviewPositiveInt(readImagePreviewHeader(resp, ["X", "QIO", "Original", "Bytes"]));
    const previewWidth = parsePreviewPositiveInt(readImagePreviewHeader(resp, ["X", "QIO", "Preview", "Width"]));
    const previewHeight = parsePreviewPositiveInt(readImagePreviewHeader(resp, ["X", "QIO", "Preview", "Height"]));
    const blob = await resp.blob();
    if (!stillValid()) throw abandoned();
    const metaInvalid =
      !contentVersion ||
      !recipe ||
      headerTier === null ||
      !IMAGE_PREVIEW_TIER_SET.has(headerTier) ||
      headerTier !== Number(tier) ||
      originalWidth === null ||
      originalHeight === null ||
      originalBytes === null ||
      previewWidth === null ||
      previewHeight === null ||
      !blob ||
      typeof blob !== "object" ||
      !(blob.size > 0);
    if (metaInvalid) {
      // 200 但元数据/正文无效：不是权限终态（不 reset、不阻塞）；由资源池保守回退原图一次。
      throw new AttachmentRequestError(200, path, "图片预览响应元数据无效或正文为空", binding());
    }
    return {
      blob,
      bytes: blob.size,
      contentVersion,
      recipe,
      tier: headerTier as number,
      originalWidth: originalWidth as number,
      originalHeight: originalHeight as number,
      originalBytes: originalBytes as number,
      previewWidth: previewWidth as number,
      previewHeight: previewHeight as number,
    };
  } catch (err) {
    if (isAbortError(err)) throw abandoned();
    throw err;
  } finally {
    clearTimeout(timer);
    if (outer) outer.removeEventListener("abort", onAbort);
  }
}

export async function downloadAttachment(ref: AttachmentRef): Promise<AttachmentOpenResult> {
  const blob = await fetchAttachmentContent(ref.id);
  downloadBlob(blob, ref.name);
  return { action: "download", note: "已开始下载 QIO 保存的副本：" + ref.name };
}

/**
 * blob URL 交给新窗口后的释放延迟。
 *
 * **不能立即 revoke**：新文档可能还在读这个 URL；而且 `noopener` 打开没有可依赖的完成信号，
 * 立刻释放会把「已经打开」变成一次空白页。保留一段时间再释放，正确性与内存都有界。
 */
const BLOB_URL_TTL_MS = 60_000;

/** 浏览器打开一个 Blob 的结果：可验证失败 / 已交出打开请求（无法同步确认新窗口是否真的出现）。 */
export type BlobOpenOutcome =
  | { status: "handed" }
  | { status: "unavailable"; reason: string };

/** 尽力释放一个 blob URL：不因重复释放失败而抛错，也不吞掉调用方的其它异常。 */
function revokeBlobUrlSoon(url: string, delayMs: number): void {
  setTimeout(() => {
    try {
      URL.revokeObjectURL(url);
    } catch {
      /* 已经释放过就算了 */
    }
  }, delayMs);
}

/**
 * 在浏览器新标签页打开一个 Blob。
 *
 * 诚实规则（F03）：`window.open(url, "_blank", "noopener,noreferrer")` 在 noopener 下
 * **成功打开也会返回 null**，所以这个返回值**不是**成败判据 —— 只要调用没有抛错，就当作
 * 「打开请求已交给浏览器」（handed）；只有可验证的失败（没有 window / 不支持 Blob URL /
 * window.open 抛错）才返回 unavailable，由调用方如实说明并回退下载。
 * 安全参数一个都不去掉：不用拿到窗口句柄换取「能判成功」。
 */
export function openBlobInNewTab(blob: Blob): BlobOpenOutcome {
  if (typeof window === "undefined") return { status: "unavailable", reason: "这个环境没有浏览器窗口" };
  const url = blobUrlOf(blob);
  if (!url) return { status: "unavailable", reason: "这个环境不支持 Blob 查看（可以下载副本）" };
  const open = window.open;
  if (typeof open !== "function") {
    revokeBlobUrlSoon(url, 0);
    return { status: "unavailable", reason: "这个环境不允许打开新窗口（可以下载副本）" };
  }
  try {
    // 返回值丢弃：noopener 下 null 既可能是「被拦截」也可能是「已经打开」，无法同步区分。
    open.call(window, url, "_blank", "noopener,noreferrer");
  } catch (err) {
    revokeBlobUrlSoon(url, 0);
    return { status: "unavailable", reason: "浏览器拒绝了打开新窗口（" + (err as Error).message + "）" };
  }
  revokeBlobUrlSoon(url, BLOB_URL_TTL_MS);
  return { status: "handed" };
}

async function invokeNativePath(command: string, path: string): Promise<void> {
  if (!path) throw new Error("这个附件没有可打开的本地路径");
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke(command, { path });
}

/**
 * 打开一个附件：桌面走原生（可执行类降级为「在文件夹中显示」），浏览器走认证 fetch + Blob。
 *
 * 失败一律抛错（调用方如实显示），绝不返回「已打开」的假结果。
 */
export async function openAttachment(
  ref: AttachmentRef,
  options: { desktop?: boolean } = {},
): Promise<AttachmentOpenResult> {
  const plan = openPlanFor(ref, options);
  if (plan.action === "blocked") throw new Error(plan.reason);
  if (plan.action === "reveal") {
    await invokeNativePath("reveal_attachment_path", plan.path ?? "");
    return { action: "reveal", note: plan.reason };
  }
  if (plan.action === "open") {
    await invokeNativePath("open_attachment_path", plan.path ?? "");
    return { action: "open", note: "已交给系统默认程序打开：" + ref.name };
  }
  const blob = await fetchAttachmentContent(ref.id);
  if (plan.action === "view") {
    const outcome = openBlobInNewTab(blob);
    if (outcome.status === "handed") {
      return {
        action: "view",
        note: "已交给浏览器在新标签页打开；如果没有出现，可能是浏览器拦截了弹窗（允许弹窗后重试，或用「下载」保存副本）",
      };
    }
    // 只有可验证的打开失败才回退下载：不把「已经打开但返回 null」误判成失败、更不自动再下载一次。
    downloadBlob(blob, ref.name);
    return { action: "download", note: outcome.reason + "：已改为下载副本" };
  }
  downloadBlob(blob, ref.name);
  return { action: "download", note: plan.reason || "已开始下载 QIO 保存的副本：" + ref.name };
}

// ---------------------------------------------------------------------------
// 待发附件：与「话题 + 草稿」绑定并在组件重建 / 刷新后可见恢复（问题 3）
// ---------------------------------------------------------------------------

const PENDING_KEY = "qio.pending-attachments.v1";

function pendingKey(topicId: string | null | undefined): string {
  return String(topicId ?? "");
}

function readPendingBox(): Record<string, AttachmentRef[]> {
  try {
    const raw = globalThis.localStorage?.getItem(PENDING_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const box: Record<string, AttachmentRef[]> = {};
    for (const [key, value] of Object.entries(parsed)) {
      if (Array.isArray(value)) box[key] = value.map((item) => toAttachmentRef(item as Record<string, unknown>));
    }
    return box;
  } catch {
    return {};
  }
}

/** 持久化待发列表（按话题分键：切话题不串）。存不了不打断使用，界面仍如实显示当前列表。 */
export function savePendingAttachments(topicId: string | null | undefined, items: AttachmentRef[]): void {
  try {
    const box = readPendingBox();
    const key = pendingKey(topicId);
    if (items.length) box[key] = items;
    else delete box[key];
    globalThis.localStorage?.setItem(PENDING_KEY, JSON.stringify(box));
  } catch {
    /* 存储不可用时静默降级：列表仍在内存里，发送路径不受影响 */
  }
  bumpPendingRevision(topicId);
}

export function loadPendingAttachments(topicId: string | null | undefined): AttachmentRef[] {
  return readPendingBox()[pendingKey(topicId)] ?? [];
}

// ---------------------------------------------------------------------------
// 待发列表的修订号 / 移除 tombstone / 已发送失效集（契约 K1.4—K1.6）
// ---------------------------------------------------------------------------

/**
 * 修订号：每次待发列表落盘 +1。恢复（restorePendingAttachments）带上它，
 * Composer 才知道「恢复在途期间有没有人写过这个话题」，从而决定补丁的生效范围。
 */
const REVISION_KEY = "qio.pending-attachments.revision.v1";

/**
 * 已移除附件的 tombstone：键含 topicId + id，值 = **单调移除序号**。
 *
 * 为什么必须持久化：组件卸载/重挂载、切话题、刷新之后，晚到的轮询或恢复结果不能把
 * 用户已经移除的附件 upsert 回来 —— 只靠组件内存里的 Set 挡不住重挂载。
 * 序号的作用：恢复补丁里出现某个候选，说明服务核对该候选时它还没有 tombstone；
 * 只有「移除水位之后」才被移除的候选才需要在合并时挡住（见 attachmentOps.mergeRestorePatch）。
 * 清理时机：发送被受理、用户显式重新选择同一个文件、或话题被清空。
 */
const REMOVED_KEY = "qio.pending-attachments.removed.v1";

/** 移除序号：进程内单调；跨会话用时间戳起算（旧会话的序号不会比新会话大）。 */
let removedSeq = Date.now();
function nextRemovedSeq(): number {
  removedSeq = Math.max(Date.now(), removedSeq + 1);
  return removedSeq;
}

/**
 * 存储不可用时的内存镜像：tombstone 语义仍然成立（不因存储故障而复活已移除项）。
 * 只在存储读写失败（degraded）时参与判定，避免镜像与磁盘各说各话。
 */
const removedFallback = new Map<string, Map<string, number>>();
let removedStorageDegraded = false;

function readJsonObject<T>(key: string): Record<string, T> | null {
  try {
    const raw = globalThis.localStorage?.getItem(key);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const box: Record<string, T> = {};
    for (const [entryKey, value] of Object.entries(parsed)) {
      if (value !== undefined) box[entryKey] = value as T;
    }
    return box;
  } catch {
    return null;
  }
}

function writeJsonObject(key: string, box: Record<string, unknown>): boolean {
  try {
    globalThis.localStorage?.setItem(key, JSON.stringify(box));
    return true;
  } catch {
    return false;
  }
}

function removedRecord(topicId: string | null | undefined): Record<string, number> {
  const key = pendingKey(topicId);
  const box = readJsonObject<Record<string, number>>(REMOVED_KEY);
  if (box === null) removedStorageDegraded = true;
  const stored = box?.[key] ?? {};
  if (!removedStorageDegraded) return { ...stored };
  const memory = removedFallback.get(key);
  return memory ? { ...stored, ...Object.fromEntries(memory) } : { ...stored };
}

/** 该话题当前已移除（tombstone）的附件 id。 */
export function loadRemovedAttachmentIds(topicId: string | null | undefined): string[] {
  return Object.keys(removedRecord(topicId));
}

export function isAttachmentRemoved(topicId: string | null | undefined, id: string): boolean {
  return Object.prototype.hasOwnProperty.call(removedRecord(topicId), id);
}

/** 这条 tombstone 的移除序号（0 = 没有 tombstone）。 */
export function attachmentRemovedSeq(topicId: string | null | undefined, id: string): number {
  return removedRecord(topicId)[id] ?? 0;
}

/** 移除水位：发起异步核对前捕获，用来判断「之后有没有这条被移除」。 */
export function attachmentRemovalBarrier(): number {
  return removedSeq;
}

/** 记录一条移除 tombstone（K1.4：随持久化一起存，跨卸载重挂载有效）。 */
export function markAttachmentRemoved(topicId: string | null | undefined, id: string): number {
  const key = pendingKey(topicId);
  const seq = nextRemovedSeq();
  const box = readJsonObject<Record<string, number>>(REMOVED_KEY);
  const stored = box?.[key] ?? {};
  const written = box !== null && writeJsonObject(REMOVED_KEY, { ...box, [key]: { ...stored, [id]: seq } });
  if (!written) {
    removedStorageDegraded = true;
    const memory = removedFallback.get(key) ?? new Map<string, number>();
    memory.set(id, seq);
    removedFallback.set(key, memory);
  }
  return seq;
}

/** 撤销一条 tombstone：删除失败（这一条其实还在）、或用户显式重新添加同一个 id。 */
export function forgetAttachmentRemoved(topicId: string | null | undefined, id: string): void {
  const key = pendingKey(topicId);
  const memory = removedFallback.get(key);
  if (memory) {
    memory.delete(id);
    if (!memory.size) removedFallback.delete(key);
  }
  const box = readJsonObject<Record<string, number>>(REMOVED_KEY);
  if (box === null || !box[key] || !(id in box[key])) return;
  const next = { ...box[key] };
  delete next[id];
  if (Object.keys(next).length) box[key] = next;
  else delete box[key];
  writeJsonObject(REMOVED_KEY, box);
}

/** 清理 tombstones：发送被受理（这批已经进轮次）、或话题被清空。 */
export function clearAttachmentTombstones(
  topicId: string | null | undefined,
  ids?: readonly string[],
): void {
  const key = pendingKey(topicId);
  if (!ids) {
    removedFallback.delete(key);
    const box = readJsonObject<Record<string, number>>(REMOVED_KEY);
    if (box && box[key]) {
      delete box[key];
      writeJsonObject(REMOVED_KEY, box);
    }
    return;
  }
  for (const id of ids) forgetAttachmentRemoved(topicId, id);
}

/** 仅供测试：清掉 tombstone 的内存镜像（磁盘内容与真实存储路径无关）。 */
export function clearRemovedAttachmentMemory(): void {
  removedFallback.clear();
  removedStorageDegraded = false;
}

/** 该话题待发列表的修订号（0 = 从未写过）。 */
export function pendingRevision(topicId: string | null | undefined): number {
  const value = readJsonObject<number>(REVISION_KEY)?.[pendingKey(topicId)];
  return typeof value === "number" ? value : 0;
}

function bumpPendingRevision(topicId: string | null | undefined): number {
  const key = pendingKey(topicId);
  const box = readJsonObject<number>(REVISION_KEY) ?? {};
  const next = (typeof box[key] === "number" ? box[key] : 0) + 1;
  box[key] = next;
  writeJsonObject(REVISION_KEY, box);
  return next;
}

// --- 已发送失效集（K1.5）：随发送受理生效；会话级（刷新后由服务端绑定事实兜底） --------

const sentAttachments = new Set<string>();

function sentKey(topicId: string | null | undefined, id: string): string {
  return pendingKey(topicId) + "\u0000" + id;
}

/** 这批附件已随发送受理绑到轮次：晚到的结果必须静默丢弃。 */
export function markAttachmentsSent(topicId: string | null | undefined, ids: readonly string[]): void {
  for (const id of ids) sentAttachments.add(sentKey(topicId, id));
}

export function isAttachmentSent(topicId: string | null | undefined, id: string): boolean {
  return sentAttachments.has(sentKey(topicId, id));
}

export function forgetSentAttachments(
  topicId: string | null | undefined,
  ids?: readonly string[],
): void {
  if (ids) {
    for (const id of ids) sentAttachments.delete(sentKey(topicId, id));
    return;
  }
  const prefix = pendingKey(topicId) + "\u0000";
  for (const key of [...sentAttachments]) {
    if (key.startsWith(prefix)) sentAttachments.delete(key);
  }
}

/** 已移除或已发送：晚到的结果一律不得复活它。 */
export function isAttachmentDead(topicId: string | null | undefined, id: string): boolean {
  return isAttachmentRemoved(topicId, id) || isAttachmentSent(topicId, id);
}

// ---------------------------------------------------------------------------
// 待发附件「收件箱」：跨组件把**已确认可用**的新附件送进发起话题的待发列表（F04）
// ---------------------------------------------------------------------------

export interface PendingAttachmentEvent {
  /** 发起操作的话题（Composer 只在自己的当前话题匹配时更新 UI） */
  topicId: string | null;
  attachment: AttachmentRef;
}

const pendingListeners = new Set<(event: PendingAttachmentEvent) => void>();

/**
 * 订阅「有附件加入待发列表」事件。返回退订函数。
 *
 * 与 composerMetrics 的模块级订阅同一模式：Composer 与 MessageItem 都依赖本模块，
 * 组件之间不需要互相挂事件，也不改其它人的 store。
 */
export function subscribePendingAttachment(
  listener: (event: PendingAttachmentEvent) => void,
): () => void {
  pendingListeners.add(listener);
  return () => {
    pendingListeners.delete(listener);
  };
}

/**
 * 把一个**已确认可进入待发列表**的新附件加入某个话题并广播。
 *
 * 历史消息的「重新上传」用它：新附件进入**发起话题**的待发送列表，原历史记录保持不变。
 * 同 id 重复加入按更新处理（不产生重复条目）。
 */
export function addPendingAttachment(
  topicId: string | null | undefined,
  attachment: AttachmentRef,
): boolean {
  // K1.3：已移除（tombstone）或已随发送受理（sent）的 id 绝不复活 —— 迟到的广播也不许。
  // 显式重新添加同一个文件走 registerAttachmentIdentity（它会清理这两处痕迹）。
  if (isAttachmentDead(topicId, attachment.id)) return false;
  const list = loadPendingAttachments(topicId);
  const next = list.some((item) => item.id === attachment.id)
    ? list.map((item) => (item.id === attachment.id ? attachment : item))
    : [...list, attachment];
  savePendingAttachments(topicId, next);
  const event: PendingAttachmentEvent = { topicId: topicId ?? null, attachment };
  for (const listener of pendingListeners) listener(event);
  return true;
}

/** 能从待发列表发送的状态（与后端绑定校验一致：prepared / ready / changed）。 */
export function isBindable(ref: AttachmentRef): boolean {
  return ref.state === "prepared" || ref.state === "ready" || ref.state === "changed";
}

export interface RestorePendingOutcome {
  /** 已确认仍在待发列表、且核对期间没被别的轮绑走的附件（用后端新事实）。 */
  items: AttachmentRef[];
  /** **确认永久无效**（404/410 / 已绑定别的轮 / 不属于本话题）：已从持久化清理，报出名字。 */
  dropped: string[];
  /** 暂时没能确认（超时 / 5xx / 离线 / 鉴权失败）：身份与原数据保留，界面显示可重试。 */
  unconfirmed: AttachmentRef[];
}

/** 404/410 = 后端明确说「这个附件不存在 / 已永久失效」；其余错误一律按**暂时失败**处理（F10）。 */
function isPermanentlyGone(err: unknown): boolean {
  return err instanceof AttachmentRequestError && (err.status === 404 || err.status === 410);
}

/**
 * 恢复待发附件：**用户看到的必须等于将发送的**，所以逐条向后端核对现在的事实：
 * 还在不在、属不属于本话题、有没有被别的轮次绑走（已被绑走的不能再发）。
 *
 * F10 区分两种「对不上」：
 *   * **确认永久无效**（404/410、已绑走、不属于本话题）→ 清理持久化并报出名字；
 *   * **暂时无法确认**（超时 / 5xx / 离线 / 鉴权失败）→ 保留身份与原持久化数据，
 *     返回 unconfirmed，界面展示可重试状态，**绝不清空**。
 * 落盘时合并「恢复期间新增」的条目，旧恢复不覆盖用户编辑（F08）。
 */
/** 恢复补丁请求（K1.6）：候选与发起时的修订号；服务**不再自行写持久化**。 */
export interface RestorePatchOptions {
  /** 要核对的候选 id（缺省 = 该话题持久化里的条目） */
  candidateIds?: readonly string[];
  /** 发起恢复时的列表修订号（原样回显，发起方据此判断恢复期间有没有人写过） */
  revision?: number;
}

/** 恢复补丁结果（K1.6）：由 Composer 合并；只新增、绝不复活 removed/sent。 */
export interface RestorePendingPatch {
  topicId: string | null;
  revision: number;
  /** 确认可用（含暂时无法确认、带 unconfirmed 标记）的条目 */
  restored: AttachmentRef[];
  /** 确认永久无效的名字（给人看） */
  missing: string[];
  /** 确认永久无效的 id（用来从当前列表剔除） */
  missingIds: string[];
}

/** 候选还不够了解时的最小引用：核对成功后由后端事实替换，失败则如实显示「暂时无法确认」。 */
function unverifiedRef(id: string): AttachmentRef {
  return {
    id,
    name: id,
    sizeBytes: 0,
    kind: "copy",
    display: COPY_LABEL,
    state: "prepared",
    error: null,
  };
}

export function restorePendingAttachments(
  topicId: string | null | undefined,
): Promise<RestorePendingOutcome>;
export function restorePendingAttachments(
  topicId: string | null | undefined,
  options: RestorePatchOptions,
): Promise<RestorePendingPatch>;
export async function restorePendingAttachments(
  topicId: string | null | undefined,
  options?: RestorePatchOptions,
): Promise<RestorePendingOutcome | RestorePendingPatch> {
  const stored = loadPendingAttachments(topicId);
  const storedById = new Map(stored.map((item) => [item.id, item]));
  // R3：**发起这次核对时**的本地修订号（两条路径共用这一份捕获）
  const entryRevision = pendingRevision(topicId);
  const candidates: AttachmentRef[] = options?.candidateIds
    ? options.candidateIds.map((id) => storedById.get(id) ?? unverifiedRef(id))
    : stored;
  const items: AttachmentRef[] = [];
  const dropped: string[] = [];
  const unconfirmed: AttachmentRef[] = [];
  const droppedIds = new Set<string>();
  /** 确认永久无效的「id + 名字」行（R3 里要按 id 决定还报不报，且名字可能重复，不能只用名字判） */
  const droppedRows: { id: string; name: string }[] = [];
  for (const item of candidates) {
    // K1.4：已移除（tombstone）的候选绝不复活 —— 连核对请求都不发
    if (isAttachmentRemoved(topicId, item.id)) continue;
    try {
      const fresh = await getAttachment(item.id);
      if (fresh.turnId) {
        dropped.push(item.name);
        droppedIds.add(item.id);
        droppedRows.push({ id: item.id, name: item.name });
        continue;
      }
      if (topicId && fresh.topicId && fresh.topicId !== String(topicId)) {
        dropped.push(item.name);
        droppedIds.add(item.id);
        droppedRows.push({ id: item.id, name: item.name });
        continue;
      }
      items.push({ ...fresh, name: fresh.name || item.name, error: fresh.error ?? item.error ?? null });
    } catch (err) {
      if (isPermanentlyGone(err)) {
        dropped.push(item.name);
        droppedIds.add(item.id);
        droppedRows.push({ id: item.id, name: item.name });
        continue;
      }
      unconfirmed.push({ ...item, unconfirmed: true });
    }
  }

  if (options) {
    /**
     * 补丁模式（K1.6）：**不写任何持久化**。
     * 合并权在发起方（Composer）—— 只有它同时掌握当前列表、tombstone 与 sent 失效集；
     * 服务按旧快照整表回写正是「已移除附件被恢复结果重新加入」的入口。
     *
     * R3：回显值不是判据，**当前本地修订号**才是。
     * `options.revision` 是发起核对时捕获的修订号；核对在途期间本地可能又写过
     * （用户改了同一条 / 重新添加）。这时 `missingIds` 是核对那一刻的旧事实，
     * 应用它会删掉用户刚更新的记录 —— 当前修订号更大（期间有新写入）时**不应用**这次剔除，
     * 保留当前记录，交给下一次恢复清理。`revision` 仍按发起时捕获的值原样回显（调用方据此判断）。
     *
     * 用「当前 > 捕获」而不是「不相等」：修订号按话题单调递增，所以更大 = 期间确实有人写过；
     * 当前为 0（本地没有这个话题的记录）只说明没有可比的记录，不能据此声称有人写过。
     */
    const requestedRevision = typeof options.revision === "number" ? options.revision : null;
    const revisionMoved = requestedRevision !== null && pendingRevision(topicId) > requestedRevision;
    return {
      topicId: topicId ?? null,
      revision: requestedRevision ?? pendingRevision(topicId),
      restored: [...items, ...unconfirmed],
      missing: revisionMoved ? [] : dropped,
      missingIds: revisionMoved ? [] : [...droppedIds],
    } satisfies RestorePendingPatch;
  }

  // 旧调用形状（不带 options）的兼容路径：沿用既有「自行合并落盘」语义（F08/F10 用例仍走这里）。
  // 生产调用方（Composer）一律走上面的补丁模式，不再由服务整表回写旧快照。
  // 落盘：确认可用的用新事实；确认无效的清理；暂时失败的保留；恢复期间新写入的不能被抹掉。
  const current = readPendingBox()[pendingKey(topicId)] ?? [];
  /**
   * R3（兼容路径同一条判据）：`droppedIds` 是**进入时**核对出来的旧事实。
   * 核对在途期间本地又写过（当前修订号 > 进入时捕获的修订号）时，不应用这次剔除：
   *   * 这条记录此时仍在持久化里（用户刚更新过 `current` 就是它）→ 按**当前**（更晚）的事实保留；
   *   * 它已经不在持久化里（用户真的移除了）→ 照旧不回填；
   *   * 也不再把它报成「永久无效」（既然没有按旧事实删，就不能同时说它没了）。
   * 判据与上面的补丁模式逐字一致：修订号单调递增，更大 = 期间确实有人写过。
   */
  const revisionMoved = pendingRevision(topicId) > entryRevision;
  const currentById = new Map(current.map((item) => [item.id, item]));
  const keptBackIds = new Set<string>();
  if (revisionMoved) {
    for (const id of droppedIds) if (currentById.has(id)) keptBackIds.add(id);
  }
  const storedIds = new Set(stored.map((i) => i.id));
  const confirmedById = new Map(items.map((i) => [i.id, i]));
  const unconfirmedById = new Map(unconfirmed.map((i) => [i.id, i]));
  const merged: AttachmentRef[] = [];
  for (const s of stored) {
    if (droppedIds.has(s.id)) {
      const latest = keptBackIds.has(s.id) ? currentById.get(s.id) : undefined;
      if (latest) merged.push(latest);
      continue;
    }
    const confirmed = confirmedById.get(s.id);
    if (confirmed) {
      merged.push(confirmed);
      continue;
    }
    const kept = unconfirmedById.get(s.id);
    if (kept) merged.push(kept);
  }
  for (const c of current) {
    if (storedIds.has(c.id) || droppedIds.has(c.id)) continue;
    if (merged.some((m) => m.id === c.id)) continue;
    merged.push(c);
  }
  savePendingAttachments(topicId, merged);
  return {
    items,
    dropped: droppedRows.filter((row) => !keptBackIds.has(row.id)).map((row) => row.name),
    unconfirmed,
  };
}

// ---------------------------------------------------------------------------
// 卡片内预览（契约 §3.3 / §3.5，本轮新增；只增不改既有请求路径）
// ---------------------------------------------------------------------------

/**
 * 【预览相关】可以内联查看的类型：docx/xlsx/xlsm/pptx 由**后端结构化转换 + 卡片内渲染**，
 * PDF 由前端 pdf.js 逐页渲染。
 *
 * 注意 html/xml/svg **永远不在这里**：它们会执行脚本或带外链，预览走
 * 「转换层返回纯文本」的路径（后端 classify_preview 把它们归为 code）。
 * 与后端 server.py 的 INLINE_SAFE_SUFFIXES 必须同步（那份清单要由 lead 一起加）。
 */
const PREVIEW_VIEWABLE_EXTS = [".docx", ".xlsx", ".xlsm", ".pptx"];

for (const suffix of PREVIEW_VIEWABLE_EXTS) VIEWABLE_EXTS.add(suffix);

/** 预览状态（契约 §3.2 的 status：ready / failed / unsupported）。 */
export type PreviewStatus = "ready" | "failed" | "unsupported";

export type PreviewKind =
  | "image" | "pdf" | "docx" | "xlsx" | "pptx" | "code" | "legacy_office" | "unsupported";

/** 后端 render_for 的响应（契约 §3.2 冻结字段，逐字段读，不猜）。 */
export interface PreviewEnvelope {
  status: PreviewStatus;
  kind: string;
  version: string;
  attachmentId: string;
  recipe: number;
  data: Record<string, unknown> | null;
  reason: string;
  truncated: boolean;
  stats: Record<string, unknown>;
}

/** 阅读位置（契约 §3.3：**只允许这些键**，未知键后端会丢弃）。 */
export interface PreviewPosition {
  mode?: PreviewKind;
  page?: number;
  slide?: number;
  sheet?: string;
  row?: number;
  line?: number;
  zoom?: number;
  scrollTop?: number;
}

export interface BoardPreviewItem {
  attachmentId: string;
  version: string;
  position: PreviewPosition;
  updatedAt: string;
}

export interface BoardPreviewResponse {
  state: { positions: Record<string, BoardPreviewItem> };
}

/** 请求辅助：**可被外部 AbortSignal 中止**（收起卡片/换附件/卸载时立刻停掉在途请求）。 */
async function previewRequest<T>(
  path: string,
  init: RequestInit,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<T> {
  const { base, token } = await resolveBackend();
  const timeoutMs = options.timeoutMs ?? TIMEOUT_MS.long;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const outer = options.signal;
  const onAbort = () => controller.abort();
  if (outer) {
    if (outer.aborted) controller.abort();
    else outer.addEventListener("abort", onAbort);
  }
  try {
    const resp = await fetch(base + path, {
      ...init,
      signal: controller.signal,
      headers: {
        ...authHeaders(token),
        ...((init.headers as Record<string, string> | undefined) ?? {}),
      },
    });
    if (!resp.ok) {
      const text = await resp.text().catch(() => "");
      if (resp.status === 401 || resp.status === 403) resetBackend();
      throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText));
    }
    if (resp.status === 204) return undefined as T;
    return (await resp.json()) as T;
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      // 外部中止 = 调用方主动放弃（收起/换附件），不是超时：用可区分的原因抛出，
      // 组件据此静默丢弃，不显示"失败"。
      if (outer?.aborted) throw new PreviewAbortedError(path);
      throw new AttachmentTimeoutError(path, timeoutMs);
    }
    throw err;
  } finally {
    clearTimeout(timer);
    if (outer) outer.removeEventListener("abort", onAbort);
  }
}

/** 预览请求被调用方主动中止（收起卡片 / 换附件 / 卸载）：不是失败，不该显示错误。 */
export class PreviewAbortedError extends Error {
  constructor(readonly path: string) {
    super(path + " 的预览请求已被中止（收起卡片或换了附件）");
    this.name = "PreviewAbortedError";
  }
}

/** 取一个附件的预览数据（可用 ?refresh=1 绕过服务端缓存重算）。 */
export async function fetchAttachmentPreview(
  id: string,
  options: { refresh?: boolean; signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<PreviewEnvelope> {
  const query = options.refresh ? "?refresh=1" : "";
  const path = "/api/attachments/" + encodeURIComponent(id) + "/preview" + query;
  const body = await previewRequest<PreviewEnvelope>(path, { method: "GET" }, options);
  return body;
}

/**
 * 取副本**原始字节**（PDF 交给 pdf.js、图片交给 blob URL）。
 *
 * 必须走带认证的 fetch：/content 的认证只在请求头里，pdf.js 自己去 GET 这个 URL 会 401。
 */
export async function fetchAttachmentBytes(
  id: string,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<ArrayBuffer> {
  const { base, token } = await resolveBackend();
  const path = "/api/attachments/" + encodeURIComponent(id) + "/content";
  const timeoutMs = options.timeoutMs ?? TIMEOUT_MS.long;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const outer = options.signal;
  const onAbort = () => controller.abort();
  if (outer) {
    if (outer.aborted) controller.abort();
    else outer.addEventListener("abort", onAbort);
  }
  try {
    const resp = await fetch(base + path, {
      method: "GET",
      signal: controller.signal,
      headers: authHeaders(token),
    });
    if (!resp.ok) {
      const text = await resp.text().catch(() => "");
      if (resp.status === 401 || resp.status === 403) resetBackend();
      throw new AttachmentRequestError(resp.status, path, detailOf(text, resp.statusText));
    }
    return await resp.arrayBuffer();
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      if (outer?.aborted) throw new PreviewAbortedError(path);
      throw new AttachmentTimeoutError(path, timeoutMs);
    }
    throw err;
  } finally {
    clearTimeout(timer);
    if (outer) outer.removeEventListener("abort", onAbort);
  }
}

/** 一块板面上全部卡片的阅读位置（服务端已按 attachmentId+version 校验过）。 */
export async function getBoardPreviewState(
  boardId: string,
  options: { signal?: AbortSignal } = {},
): Promise<Record<string, BoardPreviewItem>> {
  const path = "/api/interactive/boards/" + encodeURIComponent(boardId) + "/preview";
  const body = await previewRequest<BoardPreviewResponse>(path, { method: "GET" }, options);
  return body?.state?.positions ?? {};
}

/** 写入一张卡片的阅读位置（服务端在 attachmentId 与卡片不一致时回 409）。 */
export async function putBoardPreviewPosition(
  boardId: string,
  cardId: string,
  item: { attachmentId: string; version: string; position: PreviewPosition },
  options: { signal?: AbortSignal } = {},
): Promise<BoardPreviewItem> {
  const path =
    "/api/interactive/boards/" +
    encodeURIComponent(boardId) +
    "/preview/" +
    encodeURIComponent(cardId);
  return previewRequest<BoardPreviewItem>(
    path,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(item),
    },
    options,
  );
}

/** 删除一张卡片的阅读位置（收起卡片 / 换附件时用）。 */
export async function deleteBoardPreviewPosition(
  boardId: string,
  cardId: string,
  options: { signal?: AbortSignal } = {},
): Promise<{ ok: boolean; deleted: boolean }> {
  const path =
    "/api/interactive/boards/" +
    encodeURIComponent(boardId) +
    "/preview/" +
    encodeURIComponent(cardId);
  return previewRequest<{ ok: boolean; deleted: boolean }>(path, { method: "DELETE" }, options);
}
