/**
 * 多媒体附件的**读取事实**（契约 §4.4、§5.1）。
 *
 * 唯一的职责：把后端给出的诚实事实翻成界面能直接显示的人话。**不判断交付结果** ——
 * 有没有交付、为什么没交付都由后端如实给出，界面只负责照原样呈现，绝不美化。
 *
 * 边界（必须守住）：
 *   * 「已交付模型」是**请求侧的事实**，不等于「模型理解正确」；
 *   * 抽样帧必须写明时间点与「不是逐帧」；转写文字只代表实际得到的文字；
 *   * 没有能力 / 没有转换程序时，把后端的具体原因原样带出来（不缩写成「不支持」）。
 */

import { previewKindOf } from "./conversation/previewBridge";
import { attachmentActions, type AttachmentRef } from "../services/attachments";

export type MediaKind = "image" | "audio" | "video";

/** 五态词（契约 §5.1）：界面与文档统一用这五个词。 */
export const MEDIA_STATES = [
  "附件已保存",
  "预览可用",
  "内容已处理",
  "已交付模型",
  "回答已完成",
] as const;

export type MediaState = (typeof MEDIA_STATES)[number];

export const MEDIA_SOURCE_FACTS = {
  states: [...MEDIA_STATES],
} as const;

const AUDIO_EXTS = new Set([
  ".mp3",
  ".wav",
  ".m4a",
  ".aac",
  ".flac",
  ".ogg",
  ".oga",
  ".opus",
  ".wma",
  ".amr",
  ".aiff",
]);

const VIDEO_EXTS = new Set([
  ".mp4",
  ".mov",
  ".m4v",
  ".avi",
  ".mkv",
  ".webm",
  ".wmv",
  ".flv",
  ".mpeg",
  ".mpg",
  ".ts",
  ".3gp",
]);

/** 后端 classify_media_kind 认定的图片扩展名（与 backend/services/attachments.py 同一份口径）。 */
const IMAGE_EXTS = new Set([
  ".png",
  ".jpg",
  ".jpeg",
  ".gif",
  ".webp",
  ".bmp",
  ".tif",
  ".tiff",
  ".ico",
]);

/** 三类媒体的界面短标签（不写「多媒体」这种笼统词）。 */
export const MEDIA_KIND_LABELS: Record<MediaKind, string> = {
  image: "图片",
  audio: "音频",
  video: "视频",
};

/** 按扩展名认音视频；不是就返回 null（**不猜**文件类型）。 */
export function mediaKindOfName(name: string | null | undefined): MediaKind | null {
  const value = String(name ?? "").trim().toLowerCase();
  const dot = value.lastIndexOf(".");
  if (dot < 0) return null;
  const ext = value.slice(dot);
  if (AUDIO_EXTS.has(ext)) return "audio";
  if (VIDEO_EXTS.has(ext)) return "video";
  return null;
}

/**
 * 入口区的能力提示：**说真话**。
 *
 * 交付与否由**本次真实使用的链路**决定（适配器能力声明是唯一事实来源），
 * 所以这里只说明「会怎么处理」与「没有能力时会怎样」，绝不承诺一定看得见 / 听得见。
 */
export const MEDIA_CAPABILITY_HINT: Record<MediaKind, string> = {
  image:
    "图片：本次链路有视觉能力时把真实字节交给模型自己看；没有视觉能力就如实标注未交付，不编造画面描述",
  audio:
    "音频：本次链路声明了音频能力就交付字节、声明了转写通道就给出转写文字；两者都没有就如实说未交付（不编造语音内容）",
  video:
    "视频：按时间点抽样帧交付（抽样，不是逐帧读完）；本机没有可用的转换程序（ffmpeg）时如实说不能抽样",
};

/**
 * 一个**真正有文件**的附件到底是哪类媒体：**先认后端 media_kind**（唯一权威），
 * 没有才按扩展名归类。
 *
 * 不猜：后端没声明、扩展名也不在音视频 / 图片名单里 → null（非媒体附件，界面不出媒体事实）。
 */
export function mediaKindOfAttachment(input: {
  name?: string | null;
  mediaKind?: string | null;
}): MediaKind | null {
  const declared = String(input.mediaKind ?? "").trim().toLowerCase();
  if (declared === "image" || declared === "audio" || declared === "video") return declared;
  const byName = mediaKindOfName(input.name);
  if (byName) return byName;
  const value = String(input.name ?? "").trim().toLowerCase();
  const dot = value.lastIndexOf(".");
  if (dot < 0) return null;
  return IMAGE_EXTS.has(value.slice(dot)) ? "image" : null;
}

/** 这种格式不能内联预览时的一句话（可打开副本 / 下载，不等于没读到内容）。 */
export const MEDIA_PREVIEW_UNAVAILABLE: Record<MediaKind, string> = {
  image: "这种图片格式不能内联预览（可以打开副本或下载）",
  audio: "这种音频格式不能内联播放（可以打开副本或下载）",
  video: "这种视频格式不能内联播放（可以打开副本或下载）",
};

/**
 * 一个附件**此刻**的预览可用性（摘要 / 详情 / 预览按钮的唯一判据）。
 *
 * 三件事缺一不可：
 *   1. 当前可读取状态：ready / changed 才读得到；prepared / missing / failed 都不可读；
 *   2. 格式能力：扩展名只说明这种格式能不能内联渲染（previewKindOf，不做别的猜测）；
 *   3. 当前上下文有没有预览入口：输入区没有；消息区取决于预览桥是否接线。
 *
 * `reason` 是给用户看的那一句，也是恢复操作的指路牌：只要附件给了真实的
 * `attachmentActions`，就指向当下真能点的那个操作（重试 / 重新定位 / 重新上传）。
 */
export interface AttachmentPreviewAvailability {
  /** 真的能打开只读预览：状态可读 + 格式支持 + 当前上下文有入口，三者同时成立 */
  available: boolean;
  /** 不可预览的具体原因（可预览时是空串）；摘要 / 详情 / 按钮共用这一句 */
  reason: string;
  readable: boolean;
  formatSupported: boolean;
  entryAvailable: boolean;
}

/** 预览不可用原因（唯一词表；避免摘要、详情、按钮各写一套）。 */
export const ATTACHMENT_PREVIEW_REASONS = {
  preparing: "准备中，还没有可预览的文件",
  missing: "文件不在原位",
  failed: "读取失败",
  unconfirmed: "暂时无法确认",
  unknown: "状态未知，暂时不能预览",
  format: "这种格式不能内联预览（可以打开副本或下载）",
  noEntry: "当前没有预览入口",
} as const;

const RECOVERY_LABELS = {
  retry: "重试",
  relocate: "重新定位",
  reupload: "重新上传",
} as const;

/** 状态对应的恢复优先顺序：丢失先重新定位；失败先重试；都只指向真实存在的动作。 */
function recoveryHintOf(attachment: AttachmentRef, state: string): string {
  const actions = attachmentActions(attachment);
  const order =
    state === "missing"
      ? (["relocate", "reupload", "retry"] as const)
      : (["retry", "reupload", "relocate"] as const);
  const action = order.find((candidate) => actions.includes(candidate));
  return action ? "，先" + RECOVERY_LABELS[action] : "";
}

/**
 * 一个附件此刻的预览可用性：**可读状态 + 格式能力 + 当前上下文入口**。
 *
 * 扩展名只回答「这种格式能不能内联渲染」；能不能读、有没有入口都在这里一起裁决。
 */
export function attachmentPreviewAvailabilityOf(
  attachment: AttachmentRef,
  options: { entryAvailable?: boolean } = {},
): AttachmentPreviewAvailability {
  const state = String(attachment.state ?? "");
  const formatSupported = mediaPreviewable(attachment.name);
  const entryAvailable = options.entryAvailable === true;
  const readable = state === "ready" || state === "changed";
  let reason = "";
  if (attachment.unconfirmed) {
    reason = ATTACHMENT_PREVIEW_REASONS.unconfirmed + recoveryHintOf(attachment, state);
  } else if (state === "prepared") {
    reason = ATTACHMENT_PREVIEW_REASONS.preparing;
  } else if (state === "missing") {
    reason = ATTACHMENT_PREVIEW_REASONS.missing + recoveryHintOf(attachment, state);
  } else if (state === "failed") {
    reason = ATTACHMENT_PREVIEW_REASONS.failed + recoveryHintOf(attachment, state);
  } else if (!readable) {
    reason = ATTACHMENT_PREVIEW_REASONS.unknown;
  } else if (!formatSupported) {
    const kind = mediaKindOfAttachment(attachment);
    reason = kind ? MEDIA_PREVIEW_UNAVAILABLE[kind] : ATTACHMENT_PREVIEW_REASONS.format;
  } else if (!entryAvailable) {
    reason = ATTACHMENT_PREVIEW_REASONS.noEntry;
  }
  return { available: reason === "", reason, readable, formatSupported, entryAvailable };
}

/**
 * **还没发出**时，一个真实附件已经知道的读取事实。
 *
 * 只陈述此刻就能确定的事：
 *   1. 眼下能不能预览（可读状态 + 格式 + 当前入口，三件事一起裁决）；
 *   2. 已知限制 / 会怎么读（由本次链路的真实能力决定，不承诺一定看见 / 听见）。
 * 交付、转写、抽样一律**等本轮真实回执**——草稿阶段绝不说「已交付」。
 */
export interface AttachmentMediaPreparationFacts {
  kind: MediaKind;
  kindLabel: string;
  /** 眼下能不能在 QIO 里预览（状态可读 + 格式支持 + 当前上下文有入口） */
  previewable: boolean;
  /** 不可预览时的具体原因；可预览时是空串 */
  previewReason: string;
  /** 三个原始事实（摘要 / 详情 / 按钮共用的唯一来源） */
  preview: AttachmentPreviewAvailability;
  /** 放文件名旁的短事实 */
  brief: string;
  /** 展开后逐条说明的限制 / 会怎么读 */
  limits: string[];
}

/**
 * 草稿 / 待发附件：按它自己的媒体类型给出**逐文件**事实（不再在输入区列三条泛化说明）。
 *
 * `sendable` 由调用方按 AttachmentRef 的既有发送口径传入（ready 且未 unconfirmed）；
 * `previewEntryAvailable` 说明当前上下文有没有预览入口（输入区没有）。
 * 未就绪时只说「不会随下一条发出」，不假装它会发出去。
 */
export function attachmentMediaPreparationOf(
  attachment: AttachmentRef,
  options: { sendable?: boolean; previewEntryAvailable?: boolean } = {},
): AttachmentMediaPreparationFacts | null {
  const kind = mediaKindOfAttachment(attachment);
  if (!kind) return null;
  const kindLabel = MEDIA_KIND_LABELS[kind];
  const preview = attachmentPreviewAvailabilityOf(attachment, {
    entryAvailable: options.previewEntryAvailable === true,
  });
  const previewText = preview.available ? "可本地预览" : preview.reason;
  const sendable = options.sendable !== false;
  const briefTail =
    kind === "video"
      ? "发出后按时间点抽样（不是逐帧）"
      : kind === "audio"
        ? "发出后才知道是否交付或转写"
        : "发出后才知道是否交付";
  const brief = sendable
    ? kindLabel + " · " + previewText + " · " + briefTail
    : kindLabel + " · " + previewText + " · 还没有准备好，不会随下一条发出";
  const limits: string[] = [MEDIA_CAPABILITY_HINT[kind]];
  return {
    kind,
    kindLabel,
    previewable: preview.available,
    previewReason: preview.reason,
    preview,
    brief,
    limits,
  };
}

export interface MediaFact {
  kind: MediaKind;
  /** 短事实（例如「视频：抽样帧已交付」） */
  label: string;
  /** 是否真的读到了内容（与后端条目 `read` 同一口径） */
  read: boolean;
  /** 具体说明：时间点 / 时段 / 原因，逐条给人看 */
  detail: string;
  /** 转写文本（只有真的拿到才有；没有就是空串） */
  transcript: string;
  /** 派生处理用了谁（如 ffmpeg / 转写提供方）；没有派生就是空串 */
  engine: string;
  /** 这条材料的来源取值（未知时是空串） */
  source: string;
}

/** 一条消息上的媒体读取事实（与 stores/session 的 MessageMediaFact 同形：结构兼容即可，
 * 组件层不依赖状态机类型；缺字段就是「没有这条事实」）。 */
export interface MediaFactInput {
  id?: string;
  label?: string;
  source?: string;
  read?: boolean;
  reason?: string;
  transcript?: string | null;
  range?: { start?: number | null; end?: number | null } | null;
  frames?: { at?: number }[] | null;
  engine?: { provider?: string; model?: string } | null;
  bytes?: number;
  at?: string;
  notes?: string[];
}

/**
 * **只回答格式能力**：这种扩展名在 QIO 里有没有内联渲染器。
 *
 * 不代表此刻读得到（状态可能是 prepared / missing / failed），也不代表当前上下文
 * 有预览入口 —— 实际可用性一律走 attachmentPreviewAvailabilityOf。
 */
export function mediaPreviewable(name: string | null | undefined): boolean {
  return previewKindOf(String(name ?? "")) !== "unsupported";
}

const SOURCE_LABELS: Record<string, { kind: MediaKind; label: string; read: boolean }> = {
  image_delivered: { kind: "image", label: "图片：已交付模型", read: true },
  image_unsupported: { kind: "image", label: "图片：未交付", read: false },
  audio_delivered: { kind: "audio", label: "音频：已交付模型", read: true },
  audio_transcribed: { kind: "audio", label: "音频：已转写为文字并交付", read: true },
  audio_unsupported: { kind: "audio", label: "音频：未交付", read: false },
  video_delivered: { kind: "video", label: "视频：已交付模型", read: true },
  video_sampled: { kind: "video", label: "视频：抽样帧已交付", read: true },
  video_unsupported: { kind: "video", label: "视频：未交付", read: false },
};

interface RawFact {
  source?: unknown;
  reason?: unknown;
  transcript?: unknown;
  range?: { start?: unknown; end?: unknown } | null;
  frames?: { at?: unknown }[] | null;
  engine?: { provider?: unknown; model?: unknown } | null;
  bytes?: unknown;
}

function seconds(value: unknown): string | null {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return null;
  return `${Number.isInteger(parsed) ? parsed : Number(parsed.toFixed(2))}s`;
}

function describeRange(range: RawFact["range"]): string {
  if (!range || typeof range !== "object") return "";
  const start = seconds(range.start);
  const end = seconds(range.end);
  if (!start && !end) return "";
  return `时段 ${start ?? "开头"}–${end ?? "结尾"}`;
}

function describeFrames(frames: RawFact["frames"]): string {
  const list = Array.isArray(frames) ? frames : [];
  const times = list
    .map((frame) => seconds(frame?.at))
    .filter((value): value is string => Boolean(value));
  if (!times.length) return "";
  return `抽样时间点：${times.join("、")}`;
}

function describeEngine(engine: RawFact["engine"]): string {
  if (!engine || typeof engine !== "object") return "";
  const provider = String(engine.provider ?? "").trim();
  const model = String(engine.model ?? "").trim();
  if (!provider && !model) return "";
  return model ? `${provider || "派生处理"}/${model}` : provider;
}

function describeBytes(bytes: unknown): string {
  const parsed = Number(bytes);
  if (!Number.isFinite(parsed) || parsed <= 0) return "";
  if (parsed < 1000) return `${Math.round(parsed)} 字节`;
  const units = ["KB", "MB", "GB"];
  let value = parsed / 1000;
  let index = 0;
  while (value >= 1000 && index < units.length - 1) {
    value /= 1000;
    index += 1;
  }
  return `${value.toFixed(1)} ${units[index]}`;
}

/**
 * 把一条材料事实（或附件条目）翻成界面事实。
 *
 * 传 `undefined` / 缺 `source` 时按「本次没有交付事实」如实呈现 —— 不假装交付过。
 */
export function mediaFactsOf(raw: RawFact | undefined | null): MediaFact {
  const data: RawFact = raw && typeof raw === "object" ? raw : {};
  const source = String(data.source ?? "").trim();
  const known = SOURCE_LABELS[source];
  const reason = String(data.reason ?? "").trim();
  const engine = describeEngine(data.engine);
  const transcript = String(data.transcript ?? "");

  if (!known) {
    return {
      kind: "image",
      // 没有交付事实 = 没有交付给模型（未交付），而不是「不支持这种媒体」
      label: "未交付模型：本次没有交付事实",
      read: false,
      detail: source ? `尚未识别的来源取值：${source}` : "这条材料没有来源事实（可能只加载了元数据）",
      transcript: "",
      engine,
      source,
    };
  }

  const parts: string[] = [];
  if (known.read) {
    if (source === "video_sampled") {
      parts.push("按时间点抽样交付（**不是逐帧读完整段视频**）");
      const frames = describeFrames(data.frames);
      if (frames) parts.push(frames);
      const range = describeRange(data.range);
      if (range) parts.push(range);
    } else if (source === "audio_transcribed") {
      // 诚实边界：转写文字**只**说明拿到了哪些字；对声音本身（怎么说、有什么别的声响）
      // 一个字都不许推断。这里刻意不列举「语气 / 音乐」这类词——列举本身就成了暗示。
      parts.push("经派生转写得到文字（只代表实际得到的文字，与声音本身无关）");
      const range = describeRange(data.range);
      if (range) parts.push(range);
    } else {
      parts.push("真实字节已交给模型，由模型自己看 / 听（这是请求侧的事实）");
    }
    const size = describeBytes(data.bytes);
    if (size) parts.push(size);
    if (reason) parts.push(reason);
  } else {
    parts.push(reason || "本次没有读到内容，也没有交付给模型");
  }
  if (engine) parts.push(`派生处理：${engine}`);

  return {
    kind: known.kind,
    label: known.label,
    read: known.read,
    detail: parts.join("；"),
    transcript,
    engine,
    source,
  };
}
