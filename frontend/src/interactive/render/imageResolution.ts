/**
 * [Phase 4A2] 图片预览分辨率决策（纯函数，不 import vue / 服务层 / DOM）。
 *
 * 档位语义与后端一致：固定最长边上限 64..2048（ThumbnailTier）。
 * - 已知原图尺寸：按等比 fit 后的绘制尺寸 × dpr 计算最长边像素需求；
 * - 原图尺寸未知：保守使用 max(显示宽, 显示高) × dpr（可能多要一点像素，但不会低估成糊图）；
 * - 非法 / NaN / 负数 / 0 尺寸一律收敛到安全值，绝不因脏数据产生超大档位请求；
 * - requiredPixels > 2048、已知原图最大边 <= 目标档、purpose='detail' 或非法 purpose → 原图回退；
 * - 升档立即生效；降档仅在目标档 <= 当前档 / 2（2× 迟滞）时才切换，避免缩放边界抖动。
 *
 * 板级缩放稳定的去抖（BOARD_ZOOM_SETTLE_MS）由组件持有单一计时器；本模块只提供常量与可选计时辅助。
 */
import type { ThumbnailTier } from "./thumbnailCache";
export type { ThumbnailTier } from "./thumbnailCache";

/** 板级连续缩放停止后判定「稳定」的等待时长（毫秒）。 */
export const BOARD_ZOOM_SETTLE_MS = 200;

/** 最长边档位（升序）；与后端 IMAGE_PREVIEW_TIERS 一致。 */
export const IMAGE_RESOLUTION_TIERS: readonly ThumbnailTier[] = [64, 128, 256, 512, 1024, 2048];
/** 最大预览档位 / 最大需求像素；超过则改用原图。 */
export const IMAGE_RESOLUTION_MAX_TIER: ThumbnailTier = 2048;
/** 最小档位（脏/缺省输入的安全落点）。 */
export const IMAGE_RESOLUTION_MIN_TIER: ThumbnailTier = 64;

export interface ImageResolutionInput {
  displayWidthCss: number;
  displayHeightCss: number;
  dpr: number;
  originalWidth?: number;
  originalHeight?: number;
  currentTier?: ThumbnailTier;
  purpose: "cover" | "lite" | "detail";
}

export interface ImageResolutionDecision {
  /** 能覆盖需求的最小档位；超过 2048 / 需求不可计算时收敛到安全档位（不会超过 2048）。 */
  tier: ThumbnailTier;
  /** 最长边像素需求（含 dpr）；非法输入时为 0（不产生超大请求）。 */
  requiredPixels: number;
  /** 应直接走 A1 原图路径：detail / 需求超上限 / 已知原图最大边 <= 目标档 / 非法 purpose。 */
  useOriginalFallback: boolean;
  /** 是否同时拿到了合法（正的有限数）originalWidth 与 originalHeight。 */
  knownOriginalSize: boolean;
}

function isPositiveFinite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function safeNonNegative(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0;
}

function safeDpr(value: unknown): number {
  // dpr 非法（NaN / 0 / 负数 / 非数字）→ 1；有限正数保留（极大 dpr 由 requiredPixels > 2048 的保守回退挡住）。
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 1;
}

/** 能覆盖 requiredPixels 的最小档位；0 / 非法需求落到最小档；超过 2048 收敛到最大档（并标记回退）。 */
export function tierCoveringPixels(requiredPixels: number): ThumbnailTier {
  if (requiredPixels === Number.POSITIVE_INFINITY) return IMAGE_RESOLUTION_MAX_TIER;
  const needed = typeof requiredPixels === "number" && Number.isFinite(requiredPixels) && requiredPixels > 0 ? requiredPixels : 0;
  for (const tier of IMAGE_RESOLUTION_TIERS) {
    if (tier >= needed) return tier;
  }
  return IMAGE_RESOLUTION_MAX_TIER;
}

/**
 * 计算预览档位决策。纯函数、确定性；不读取 currentTier（迟滞由 nextTierWithHysteresis 单独处理）。
 */
export function computeImageResolution(input: ImageResolutionInput): ImageResolutionDecision {
  const raw = input && typeof input === "object" ? input : ({} as Partial<ImageResolutionInput>);
  const purpose = raw.purpose;
  const displayW = safeNonNegative(raw.displayWidthCss);
  const displayH = safeNonNegative(raw.displayHeightCss);
  const dpr = safeDpr(raw.dpr);
  const origW = raw.originalWidth;
  const origH = raw.originalHeight;
  const knownOriginalSize = isPositiveFinite(origW) && isPositiveFinite(origH);

  let requiredPixels = 0;
  if (knownOriginalSize && displayW > 0 && displayH > 0) {
    // fitScale = min(displayW/origW, displayH/origH)；paintW/H = orig * fitScale；取最长边 × dpr。
    const fitScale = Math.min(displayW / (origW as number), displayH / (origH as number));
    const paintW = (origW as number) * fitScale;
    const paintH = (origH as number) * fitScale;
    requiredPixels = Math.max(paintW, paintH) * dpr;
  } else if (knownOriginalSize) {
    // 原图已知但显示盒不完整（某一边非法 / 0）：用仍合法的显示尺寸保守估计，不因脏输入放大请求。
    requiredPixels = Math.max(displayW, displayH) * dpr;
  } else {
    // 原图未知（或原图尺寸非法）：保守用 max(displayW, displayH) × dpr；脏显示尺寸收敛为 0。
    requiredPixels = Math.max(displayW, displayH) * dpr;
  }
  if (Number.isNaN(requiredPixels) || requiredPixels < 0) requiredPixels = 0;
  // 极端大的 dpr 乘积可能溢出为 Infinity：同样视为「超过上限 → 原图」，不产生超大档位。
  const overLimit = !(requiredPixels <= IMAGE_RESOLUTION_MAX_TIER);
  const tier = overLimit ? IMAGE_RESOLUTION_MAX_TIER : tierCoveringPixels(requiredPixels);
  const invalidPurpose = purpose !== "cover" && purpose !== "lite" && purpose !== "detail";
  const originalFitsInTier = knownOriginalSize && Math.max(origW as number, origH as number) <= tier;
  const useOriginalFallback = purpose === "detail" || invalidPurpose || overLimit || originalFitsInTier;
  return { tier, requiredPixels, useOriginalFallback, knownOriginalSize };
}

function asTier(value: unknown): ThumbnailTier | undefined {
  for (const tier of IMAGE_RESOLUTION_TIERS) if (tier === value) return tier;
  return undefined;
}

/**
 * 档位迟滞：
 * - current 缺失 / 非法 → 直接采用 target；
 * - 升档（target > current）立即生效；
 * - 同档不变；
 * - 降档只有 target <= current / 2（至少降一档且为 2× 迟滞）才切换，否则保持 current。
 */
export function nextTierWithHysteresis(current: ThumbnailTier | undefined, target: ThumbnailTier): ThumbnailTier {
  const tgt = asTier(target);
  const cur = asTier(current);
  if (cur === undefined) return tgt ?? IMAGE_RESOLUTION_MIN_TIER;
  if (tgt === undefined) return cur;
  if (tgt >= cur) return tgt;
  if (tgt <= cur / 2) return tgt;
  return cur;
}

/** 下一次宏任务 / 计时器延迟（可选辅助；用于板级缩放稳定后的延期，非法 ms 收敛为 0）。 */
export function delayNextFrame(ms = 0): Promise<void> {
  const delay = typeof ms === "number" && Number.isFinite(ms) && ms > 0 ? ms : 0;
  return new Promise<void>((resolve) => {
    setTimeout(resolve, delay);
  });
}
