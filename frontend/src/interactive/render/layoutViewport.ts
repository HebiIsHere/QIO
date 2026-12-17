/**
 * 画布布局视口尺寸的首次过渡决策（R5 §10.7，纯函数，无 Vue / DOM）。
 *
 * 真实浏览器首帧渲染时视口 ref 尚未挂载、尺寸不可测：此时返回 0×0 的有效空视口，
 * 让渲染计划为空，不先按 1e6 兜底全量挂载再卸载；元素挂载后 useBoardViewportSize 的同步测量
 * 会立刻给出真实尺寸并据此建立第一个计划。特殊情况保持兼容：
 * - 已有过有效尺寸后瞬时量到 0（隐藏 / 最小化 / 切走）：沿用上一次有效尺寸，不退回全量兜底；
 * - 从未量到有效尺寸的真实零尺寸容器，等两帧 fallbackReady 后仍走旧的 1e6 兜底（不白屏）；
 * - jsdom 等没有 ResizeObserver 的测试环境（canMeasure=false）：立即旧兜底，既有测试逐项兼容。
 */
import type { ViewSize } from "../viewport";

export const LEGACY_FALLBACK_VIEWPORT: ViewSize = { w: 1_000_000, h: 1_000_000 };
export const EMPTY_LAYOUT_VIEWPORT: ViewSize = { w: 0, h: 0 };

function positive(value: unknown): number {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

export interface LayoutViewportInput {
  measured: ViewSize | null | undefined;
  clientWidth?: number;
  clientHeight?: number;
  lastValid?: ViewSize | null;
  canMeasure: boolean;
  fallbackReady: boolean;
}

export interface LayoutViewportDecision {
  size: ViewSize;
  lastValid: ViewSize | null;
  phase: "measured" | "element" | "lastValid" | "pending" | "legacy-fallback";
}

export function resolveLayoutViewportSize(input: LayoutViewportInput): LayoutViewportDecision {
  const measuredW = positive(input.measured?.w);
  const measuredH = positive(input.measured?.h);
  if (measuredW > 0 && measuredH > 0) {
    const size = { w: measuredW, h: measuredH };
    return { size, lastValid: size, phase: "measured" };
  }
  const clientW = positive(input.clientWidth);
  const clientH = positive(input.clientHeight);
  if (clientW > 0 && clientH > 0) {
    const size = { w: clientW, h: clientH };
    return { size, lastValid: size, phase: "element" };
  }
  const previous = input.lastValid && positive(input.lastValid.w) > 0 && positive(input.lastValid.h) > 0
    ? { w: positive(input.lastValid.w), h: positive(input.lastValid.h) }
    : null;
  if (previous) return { size: previous, lastValid: previous, phase: "lastValid" };
  if (input.canMeasure && !input.fallbackReady) return { size: EMPTY_LAYOUT_VIEWPORT, lastValid: null, phase: "pending" };
  return { size: LEGACY_FALLBACK_VIEWPORT, lastValid: null, phase: "legacy-fallback" };
}
