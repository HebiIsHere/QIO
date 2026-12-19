/**
 * [Phase 4A2 Agent C] 分辨率决策与档位迟滞纯函数测试（无 DOM / 无网络）。
 */
import { describe, expect, it } from "vitest";
import {
  BOARD_ZOOM_SETTLE_MS,
  IMAGE_RESOLUTION_MAX_TIER,
  IMAGE_RESOLUTION_MIN_TIER,
  IMAGE_RESOLUTION_TIERS,
  computeImageResolution,
  delayNextFrame,
  nextTierWithHysteresis,
  tierCoveringPixels,
  type ImageResolutionDecision,
  type ImageResolutionInput,
  type ThumbnailTier,
} from "../imageResolution";

function decide(over: Partial<ImageResolutionInput> = {}): ImageResolutionDecision {
  return computeImageResolution({ displayWidthCss: 0, displayHeightCss: 0, dpr: 1, purpose: "cover", ...over });
}

describe("Phase 4A2 分辨率决策 — 常量与档位集合", () => {
  it("缩放缓稳定等待 200ms；档位与最长边上限 64..2048 冻结", () => {
    expect(BOARD_ZOOM_SETTLE_MS).toBe(200);
    expect([...IMAGE_RESOLUTION_TIERS]).toEqual([64, 128, 256, 512, 1024, 2048]);
    expect(IMAGE_RESOLUTION_MIN_TIER).toBe(64);
    expect(IMAGE_RESOLUTION_MAX_TIER).toBe(2048);
  });

  it("tierCoveringPixels：最小覆盖档；超过 2048 收敛到 2048；非法/负值收敛到最小档 64", () => {
    expect(tierCoveringPixels(0)).toBe(64);
    expect(tierCoveringPixels(1)).toBe(64);
    expect(tierCoveringPixels(64)).toBe(64);
    expect(tierCoveringPixels(64.0001)).toBe(128);
    expect(tierCoveringPixels(128)).toBe(128);
    expect(tierCoveringPixels(129)).toBe(256);
    expect(tierCoveringPixels(512)).toBe(512);
    expect(tierCoveringPixels(513)).toBe(1024);
    expect(tierCoveringPixels(1024)).toBe(1024);
    expect(tierCoveringPixels(1025)).toBe(2048);
    expect(tierCoveringPixels(2048)).toBe(2048);
    expect(tierCoveringPixels(100_000)).toBe(2048);
    expect(tierCoveringPixels(Number.NaN)).toBe(64);
    expect(tierCoveringPixels(-50)).toBe(64);
    expect(tierCoveringPixels(Number.POSITIVE_INFINITY)).toBe(2048);
  });
});

describe("Phase 4A2 分辨率决策 — 最长边像素需求（含 dpr）", () => {
  it("已知原图 3200×2400 显示为 512×384：fitScale=0.16，paint=512×384，需求 512 → 档位 512，最大边 3200>512 可走预览", () => {
    const d = decide({
      purpose: "cover",
      displayWidthCss: 3200 * 0.16,
      displayHeightCss: 2400 * 0.16,
      dpr: 1,
      originalWidth: 3200,
      originalHeight: 2400,
    });
    expect(d.knownOriginalSize).toBe(true);
    expect(d.requiredPixels).toBeCloseTo(512, 6);
    expect(d.tier).toBe(512);
    expect(d.useOriginalFallback).toBe(false);
  });

  it("DPR 2 时同样 3200×2400 显示 512×384 → 需求 1024 → 档位 1024", () => {
    const d = decide({
      displayWidthCss: 512,
      displayHeightCss: 384,
      dpr: 2,
      originalWidth: 3200,
      originalHeight: 2400,
      purpose: "cover",
    });
    expect(d.requiredPixels).toBeCloseTo(1024, 6);
    expect(d.tier).toBe(1024);
    expect(d.useOriginalFallback).toBe(false);
  });

  it("fitScale 取宽高两个比例的最小值：显示盒比原图更宽高都大时按原图尺寸封顶，不放大；且原图最大边 <= 目标档 → 回退原图", () => {
    const d = decide({
      displayWidthCss: 500,
      displayHeightCss: 400,
      dpr: 1,
      originalWidth: 100,
      originalHeight: 80,
      purpose: "cover",
    });
    // fitScale = min(5,5)=5 → paint 500×400 → 需求 500 → tier 512；原图最大边 100 <= 512 → 原图回退。
    expect(d.requiredPixels).toBeCloseTo(500, 6);
    expect(d.tier).toBe(512);
    expect(d.useOriginalFallback).toBe(true);
  });

  it("显示盒高大于宽（竖图）时同样按 fit 后最长边 × dpr：原图 600×2400，显示 150×600，dpr 1 → 需求 600 → 档位 1024", () => {
    const d = decide({
      displayWidthCss: 150,
      displayHeightCss: 600,
      dpr: 1,
      originalWidth: 600,
      originalHeight: 2400,
      purpose: "cover",
    });
    expect(d.requiredPixels).toBeCloseTo(600, 6);
    expect(d.tier).toBe(1024);
    expect(d.useOriginalFallback).toBe(false); // 4096 > 1024
  });

  it("原图尺寸未知：保守用 max(displayW, displayH) × dpr；不误判 knownOriginalSize", () => {
    const d = decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: 2, purpose: "cover" });
    expect(d.knownOriginalSize).toBe(false);
    expect(d.requiredPixels).toBeCloseTo(600, 6);
    expect(d.tier).toBe(1024);
    expect(d.useOriginalFallback).toBe(false);
  });

  it("原图尺寸只给一半（缺 originalHeight 或非法）按未知处理，避免半截原图尺寸导致错误 fit", () => {
    const d1 = decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: 3200 });
    expect(d1.knownOriginalSize).toBe(false);
    expect(d1.requiredPixels).toBeCloseTo(300, 6);
    expect(d1.tier).toBe(512);
    const d2 = decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: 3200, originalHeight: Number.NaN });
    expect(d2.knownOriginalSize).toBe(false);
    expect(d2.tier).toBe(512);
  });
});

describe("Phase 4A2 分辨率决策 — 原图回退边界", () => {
  it("purpose=detail 恒 useOriginalFallback（即使需求很小、原图很大）", () => {
    const d = decide({
      purpose: "detail",
      displayWidthCss: 100,
      displayHeightCss: 80,
      dpr: 1,
      originalWidth: 3200,
      originalHeight: 2400,
    });
    expect(d.useOriginalFallback).toBe(true);
    expect(d.tier).toBe(128); // 档位本身仍按需求计算（供调用方参考），但不用于预览请求
    expect(d.requiredPixels).toBeCloseTo(100, 6);
  });

  it("requiredPixels > 2048 → 回退原图；恰好 2048 仍可预览（原图更大时）", () => {
    // 4000×3000 原图在 2049×2000 盒内 fitScale=2049/4000 → 最长边 2049 > 2048 → 回退原图。
    const over = decide({ displayWidthCss: 2049, displayHeightCss: 2000, dpr: 1, originalWidth: 4000, originalHeight: 3000 });
    expect(over.requiredPixels).toBeCloseTo(2049, 6);
    expect(over.tier).toBe(2048);
    expect(over.useOriginalFallback).toBe(true);
    const exact = decide({ displayWidthCss: 1024, displayHeightCss: 768, dpr: 2, originalWidth: 4000, originalHeight: 3000 });
    expect(exact.requiredPixels).toBeCloseTo(2048, 6);
    expect(exact.tier).toBe(2048);
    expect(exact.useOriginalFallback).toBe(false);
  });

  it("已知原图最大边 <= 目标档 → 回退原图（含恰好等于）；仅大于目标档才走预览", () => {
    const equal = decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: 512, originalHeight: 300 });
    expect(equal.tier).toBe(512);
    expect(equal.useOriginalFallback).toBe(true);
    const smaller = decide({ displayWidthCss: 200, displayHeightCss: 200, dpr: 1, originalWidth: 256, originalHeight: 256 });
    expect(smaller.tier).toBe(256);
    expect(smaller.useOriginalFallback).toBe(true);
    const bigger = decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: 513, originalHeight: 300 });
    expect(bigger.tier).toBe(512);
    expect(bigger.useOriginalFallback).toBe(false);
  });

  it("极小显示需求也至少落在 64 档；若原图 <= 64 则回退原图", () => {
    const tiny = decide({ displayWidthCss: 10, displayHeightCss: 10, dpr: 1 });
    expect(tiny.tier).toBe(64);
    expect(tiny.useOriginalFallback).toBe(false);
    const tinyOriginal = decide({ displayWidthCss: 10, displayHeightCss: 10, dpr: 1, originalWidth: 64, originalHeight: 32 });
    expect(tinyOriginal.tier).toBe(64);
    expect(tinyOriginal.useOriginalFallback).toBe(true);
  });

  it("非法 purpose 一律回退原图（防御性；类型系统外）", () => {
    const d = computeImageResolution({ displayWidthCss: 300, displayHeightCss: 200, dpr: 1, purpose: "other" as never });
    expect(d.useOriginalFallback).toBe(true);
    expect(d.tier).toBe(512);
  });
});

describe("Phase 4A2 分辨率决策 — 非法 / NaN / 负数 / 溢出尺寸保守处理", () => {
  it("所有非法显示尺寸与 dpr 组合都不产生 >2048 的档位请求，requiredPixels 保持有限非负", () => {
    const cases: Array<Partial<ImageResolutionInput>> = [
      { displayWidthCss: Number.NaN, displayHeightCss: Number.NaN, dpr: Number.NaN },
      { displayWidthCss: -4000, displayHeightCss: -3000, dpr: 2 },
      { displayWidthCss: Number.POSITIVE_INFINITY, displayHeightCss: 200, dpr: 1 },
      { displayWidthCss: Number.NEGATIVE_INFINITY, displayHeightCss: Number.POSITIVE_INFINITY, dpr: 2 },
      { displayWidthCss: 0, displayHeightCss: 0, dpr: 3 },
      { displayWidthCss: 300, displayHeightCss: 200, dpr: -2 },
      { displayWidthCss: 300, displayHeightCss: 200, dpr: 0 },
      { displayWidthCss: 300, displayHeightCss: 200, dpr: Number.NaN },
      { displayWidthCss: 300, displayHeightCss: 200, dpr: Number.POSITIVE_INFINITY },
      { displayWidthCss: 1e308, displayHeightCss: 1e308, dpr: 1e308 },
      { displayWidthCss: "1000" as never, displayHeightCss: "800" as never, dpr: "2" as never },
      { displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: Number.NaN, originalHeight: -1 },
      { displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: Number.POSITIVE_INFINITY, originalHeight: 100 },
    ];
    for (const c of cases) {
      const d = decide(c);
      expect(IMAGE_RESOLUTION_TIERS, JSON.stringify(c)).toContain(d.tier);
      expect(d.tier).toBeLessThanOrEqual(2048);
      if (Number.isFinite(d.requiredPixels)) expect(d.requiredPixels).toBeGreaterThanOrEqual(0);
      expect(Number.isNaN(d.requiredPixels)).toBe(false);
    }
    // 具体安全落点：NaN / 负数 / 0 显示与负 dpr 都按 0 需求、dpr 回退 1；不产生 >64 的档。
    expect(decide({ displayWidthCss: Number.NaN, displayHeightCss: Number.NaN, dpr: 2 }).tier).toBe(64);
    expect(decide({ displayWidthCss: -4000, displayHeightCss: -3000, dpr: 2 }).tier).toBe(64);
    expect(decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: -2 }).tier).toBe(512); // 负 dpr → 1
    expect(decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: Number.NaN }).tier).toBe(512);
    expect(decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: 0 }).tier).toBe(512);
    // 非有限 dpr（Infinity）按非法 dpr → 1 保守估计（与 thumbnailTierFor 一致）：300×200 → 档位 512，不产生超大请求。
    const overflow = decide({ displayWidthCss: 300, displayHeightCss: 200, dpr: Number.POSITIVE_INFINITY });
    expect(overflow.requiredPixels).toBeCloseTo(300, 6);
    expect(overflow.tier).toBe(512);
    expect(overflow.useOriginalFallback).toBe(false);
    // 合法但极端的 dpr × 尺寸乘积溢出为 Infinity：超过上限 → 回退原图，档位收敛到 2048（绝不请求更大档）。
    const huge = decide({ displayWidthCss: 1e308, displayHeightCss: 1e308, dpr: 1e308 });
    expect(huge.tier).toBe(2048);
    expect(huge.useOriginalFallback).toBe(true);
    // 需求乘积溢出为 Infinity（合法但极端 dpr）：同样回退原图，档位收敛到 2048。
    const productOverflow = decide({ displayWidthCss: 100, displayHeightCss: 100, dpr: 1e308 });
    expect(productOverflow.requiredPixels).toBe(Number.POSITIVE_INFINITY);
    expect(productOverflow.tier).toBe(2048);
    expect(productOverflow.useOriginalFallback).toBe(true);
    expect(tierCoveringPixels(Number.POSITIVE_INFINITY)).toBe(2048);
  });

  it("单边显示尺寸合法、另一边为 0/NaN：原图未知按仍合法的那一边估需求；不会因缺失一边变成 0", () => {
    const onlyWidth = decide({ displayWidthCss: 300, displayHeightCss: Number.NaN, dpr: 1 });
    expect(onlyWidth.requiredPixels).toBeCloseTo(300, 6);
    expect(onlyWidth.tier).toBe(512);
    const onlyHeight = decide({ displayWidthCss: 0, displayHeightCss: 700, dpr: 1 });
    expect(onlyHeight.requiredPixels).toBeCloseTo(700, 6);
    expect(onlyHeight.tier).toBe(1024);
    // 原图已知但显示盒半截：保守按合法的显示边估（不套 fitScale 以免除 0 得到 Infinity）。
    const halfKnown = decide({ displayWidthCss: 300, displayHeightCss: 0, dpr: 1, originalWidth: 3200, originalHeight: 2400 });
    expect(halfKnown.knownOriginalSize).toBe(true);
    expect(halfKnown.requiredPixels).toBeCloseTo(300, 6);
    expect(halfKnown.tier).toBe(512);
  });

  it("缺失/非对象输入不抛异常，收敛为最小档 + 回退原图", () => {
    const d = computeImageResolution(undefined as never);
    expect(d.tier).toBe(64);
    expect(d.requiredPixels).toBe(0);
    expect(d.useOriginalFallback).toBe(true);
  });
});

describe("Phase 4A2 档位迟滞 nextTierWithHysteresis — 升档立即、降档 2× 迟滞", () => {
  it("current 缺失 / 非法 target → 采用 target；非法 target → 保持 current", () => {
    expect(nextTierWithHysteresis(undefined, 512)).toBe(512);
    expect(nextTierWithHysteresis(undefined, 64)).toBe(64);
    expect(nextTierWithHysteresis(undefined, 2048)).toBe(2048);
    expect(nextTierWithHysteresis(512, 768 as ThumbnailTier)).toBe(512);
    expect(nextTierWithHysteresis(Number.NaN as never, 256)).toBe(256);
    expect(nextTierWithHysteresis(0 as never, 256)).toBe(256);
    expect(nextTierWithHysteresis(512, "512" as never)).toBe(512);
  });

  it("升档立即生效（含一次跨多档）", () => {
    expect(nextTierWithHysteresis(64, 128)).toBe(128);
    expect(nextTierWithHysteresis(64, 512)).toBe(512);
    expect(nextTierWithHysteresis(64, 1024)).toBe(1024);
    expect(nextTierWithHysteresis(128, 2048)).toBe(2048);
    expect(nextTierWithHysteresis(1024, 2048)).toBe(2048);
  });

  it("同档保持不变", () => {
    for (const tier of IMAGE_RESOLUTION_TIERS) expect(nextTierWithHysteresis(tier, tier)).toBe(tier);
  });

  it("降档只有 target <= current/2 才切换（2× 迟滞）；24 组相邻/跨档组合全部核对", () => {
    // 期望矩阵：每个 current 对每个更小 target。
    const expected: Record<number, Record<number, number>> = {
      128: { 64: 64 },
      256: { 64: 64, 128: 128 },
      512: { 64: 64, 128: 128, 256: 256 },
      1024: { 64: 64, 128: 128, 256: 256, 512: 512 },
      2048: { 64: 64, 128: 128, 256: 256, 512: 512, 1024: 1024 },
    };
    for (const current of [128, 256, 512, 1024, 2048] as ThumbnailTier[]) {
      for (const target of [64, 128, 256, 512, 1024] as ThumbnailTier[]) {
        if (target >= current) continue;
        expect(nextTierWithHysteresis(current, target), current + "→" + target).toBe(expected[current][target]);
      }
    }
  });

  it("迟滞序列：从 1024 缓慢回缩 1024→512 切一次；512→256 切；256→128；128→64；而目标略低于当前（非 2×）绝不动", () => {
    let cur: ThumbnailTier | undefined = undefined;
    cur = nextTierWithHysteresis(cur, 1024);
    expect(cur).toBe(1024);
    // 需求落到 512：恰为 2× → 允许降档。
    expect(nextTierWithHysteresis(cur, 512)).toBe(512);
    // 从 512 目标 256：恰为 2× → 允许。
    expect(nextTierWithHysteresis(512, 256)).toBe(256);
    expect(nextTierWithHysteresis(256, 128)).toBe(128);
    expect(nextTierWithHysteresis(128, 64)).toBe(64);
    // 从 2048 目标 1024 允许；但 2048→1024 后目标 512 允许；2048 直接目标 512 也允许。
    expect(nextTierWithHysteresis(2048, 1024)).toBe(1024);
    expect(nextTierWithHysteresis(2048, 512)).toBe(512);
    // 只有档位/目标不在并集或非法才保持。
    expect(nextTierWithHysteresis(512, 512)).toBe(512);
  });
});

describe("Phase 4A2 delayNextFrame 可选计时辅助", () => {
  it("解析为 Promise；非法/负延迟按立即（异步）完成", async () => {
    const p0 = delayNextFrame();
    expect(typeof p0.then).toBe("function");
    await p0;
    await delayNextFrame(-10);
    await delayNextFrame(Number.NaN);
    await delayNextFrame(1);
  });
});
