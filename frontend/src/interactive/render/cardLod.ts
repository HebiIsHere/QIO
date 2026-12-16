/**
 * 轻量层的层级与文字细节（Phase 3B B）。纯函数，无 DOM / store。
 * 缩放只决定渲染层级，不写回卡片业务字段。
 */
import type { TextTextureRole } from "./textTexture";

export type CardRenderTier = "full" | "compact" | "texture" | "overview";

/** 与 Agent A renderPlan 的 full/lite 滞回阈值保持一致。 */
const FULL_EXIT_SCALE = 0.45;
const FULL_ENTER_SCALE = 0.55;
const OVERVIEW_ENTER_SCALE = 0.15;
const OVERVIEW_EXIT_SCALE = 0.2;

/** 经典 smoothstep：输入夹到 [min,max] 后做 3t²-2t³；非有限输入按 0。 */
export function smoothstep(min: number, max: number, value: number): number {
  if (!Number.isFinite(min) || !Number.isFinite(max) || !Number.isFinite(value)) return 0;
  if (max <= min) return value >= max ? 1 : 0;
  const t = Math.max(0, Math.min(1, (value - min) / (max - min)));
  return t * t * (3 - 2 * t);
}

/** 真实文字的可见度：按屏幕字号（字号 × scale）连续淡入；纹理条取 1 - detail。 */
export function textDetail(fontSize: number, scale: number, role: "body" | "title" | "meta"): number {
  const screenSize = fontSize * scale;
  if (role === "title") return smoothstep(3.4, 6.6, screenSize);
  if (role === "meta") return smoothstep(4, 7.8, screenSize);
  return smoothstep(3.6, 7.6, screenSize);
}

/** 标题略晚于正文简化，但 25% 仍保留可辨认的标题层级。 */
export function titleDetail(fontSize: number, scale: number): number {
  return textDetail(fontSize, scale, "title");
}

/** 真实排版纹理条的高度（world 像素）：标题约 50%，正文约 34%。 */
export function textureHeight(fontSize: number, role: TextTextureRole): number {
  if (!Number.isFinite(fontSize) || fontSize <= 0) return 0;
  const ratio = role === "title" || role === "meta" ? 0.5 : 0.34;
  return Math.round(fontSize * ratio * 100) / 100;
}

/**
 * 缩放 → 渲染层级。与 Agent A 的 full/lite 判定同源；full 时无视前态。
 * lite 内 compact(>.45) / texture(.15<scale<=.45) / overview(<=.15，滞回至 >.20 才离开)。
 */
export function resolveCardTier(scale: number, previous?: CardRenderTier): CardRenderTier {
  const s = typeof scale === "number" && Number.isFinite(scale) && scale > 0 ? scale : 1;
  const full = previous === undefined
    ? s >= FULL_EXIT_SCALE
    : previous === "full" ? s >= FULL_EXIT_SCALE : s >= FULL_ENTER_SCALE;
  if (full) return "full";
  if (previous === "overview") {
    if (s <= OVERVIEW_EXIT_SCALE) return "overview";
    return s > FULL_EXIT_SCALE ? "compact" : "texture";
  }
  if (s <= OVERVIEW_ENTER_SCALE) return "overview";
  if (s > FULL_EXIT_SCALE) return "compact";
  return "texture";
}
