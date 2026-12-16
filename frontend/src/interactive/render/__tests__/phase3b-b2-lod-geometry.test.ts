import { describe, expect, it } from "vitest";
import {
  CARD_FRAME_MAX_THICKNESS,
  CARD_FRAME_MIN_THICKNESS,
  CARD_FRAME_RADIUS,
  cardFramePath,
  cardFrameThickness,
} from "../cardFrameGeometry";
import * as BoardCard from "../../../components/interactive/BoardCard.vue";
import { resolveCardTier, smoothstep, textDetail, textureHeight, titleDetail } from "../cardLod";
import type { CardRenderTier } from "../cardLod";

describe("phase3b-b cardFrameGeometry compatibility", () => {
  it("re-exports the frozen constants and frame geometry from BoardCard", () => {
    expect(BoardCard.CARD_FRAME_RADIUS).toBe(14);
    expect(BoardCard.CARD_FRAME_MIN_THICKNESS).toBe(1);
    expect(BoardCard.CARD_FRAME_MAX_THICKNESS).toBe(3);
    expect(CARD_FRAME_RADIUS).toBe(14);
    expect(CARD_FRAME_MIN_THICKNESS).toBe(1);
    expect(CARD_FRAME_MAX_THICKNESS).toBe(3);
    expect(typeof (BoardCard as any).cardFramePath).toBe("function");
    expect(typeof (BoardCard as any).cardFrameThickness).toBe("function");
  });
  it("keeps the exact evenodd ring path and right-bottom thickening", () => {
    expect(cardFramePath(260, 180)).toBe(BoardCard.cardFramePath(260, 180));
    expect(cardFrameThickness(260, 180, 10, 10)).toBe(BoardCard.cardFrameThickness(260, 180, 10, 10));
    expect(cardFrameThickness(260, 180, 260, 180)).toBeCloseTo(3, 6);
    expect(cardFrameThickness(260, 180, 130, 0)).toBeCloseTo(1, 6);
    const d = cardFramePath(260, 180);
    expect(d.match(/M /g)?.length).toBe(2);
    expect(d.match(/Z/g)?.length).toBe(2);
    expect(d).not.toContain("NaN");
    expect(cardFramePath(1, 1)).not.toContain("NaN");
    expect(cardFramePath(0, -4)).toBe(cardFramePath(1, 1));
  });
});

describe("phase3b-b cardLod", () => {
  it("smoothstep clamps and interpolates", () => {
    expect(smoothstep(2, 6, 0)).toBe(0);
    expect(smoothstep(2, 6, 2)).toBe(0);
    expect(smoothstep(2, 6, 4)).toBeCloseTo(0.5, 9);
    expect(smoothstep(2, 6, 6)).toBe(1);
    expect(smoothstep(2, 6, 9)).toBe(1);
    expect(smoothstep(2, 6, Number.NaN)).toBe(0);
    expect(smoothstep(0, 4, 0.5)).toBeGreaterThan(0);
  });
  it("textDetail: title/meta/body smooth ramps on screen font size", () => {
    expect(textDetail(14.5, 0.1, "body")).toBe(0);
    expect(textDetail(14.5, 1, "body")).toBe(1);
    expect(textDetail(14.5, 0.3, "body")).toBeGreaterThan(0);
    expect(textDetail(14.5, 0.3, "body")).toBeLessThan(1);
    // monotone in scale for finite ranges
    let last = 0;
    for (let s = 0.05; s <= 2; s += 0.05) {
      const v = textDetail(19, s, "title");
      expect(v).toBeGreaterThanOrEqual(last);
      last = v;
    }
    expect(titleDetail(19, 0.5)).toBe(textDetail(19, 0.5, "title"));
    expect(textDetail(19, 0.5, "title")).not.toBe(textDetail(11.5, 0.5, "meta"));
    expect(textDetail(14, 0.25, "body")).toBe(0);
    expect(textDetail(16, 0.25, "body")).toBeGreaterThan(0);
    expect(textDetail(19, 0.25, "title")).toBeGreaterThan(0);
    expect(textDetail(11.5, 0.25, "meta")).toBe(0);
    expect(textDetail(14, 1, "meta")).toBe(1);
  });
  it("textureHeight is ~30-38% body and ~45-55% title", () => {
    expect(textureHeight(14.5, "paragraph") / 14.5).toBeGreaterThanOrEqual(0.30);
    expect(textureHeight(14.5, "paragraph") / 14.5).toBeLessThanOrEqual(0.38);
    expect(textureHeight(19, "title") / 19).toBeGreaterThanOrEqual(0.45);
    expect(textureHeight(19, "title") / 19).toBeLessThanOrEqual(0.55);
    expect(textureHeight(0, "paragraph")).toBe(0);
    expect(textureHeight(Number.NaN, "title")).toBe(0);
  });
  it("resolveCardTier initial state threshold is >= .45 full, else lite", () => {
    expect(resolveCardTier(1)).toBe("full");
    expect(resolveCardTier(0.45)).toBe("full");
    expect(resolveCardTier(0.4499)).toBe("texture");
    expect(resolveCardTier(0.5)).toBe("full");
    expect(resolveCardTier(0.55)).toBe("full");
    expect(resolveCardTier(0.3)).toBe("texture");
    expect(resolveCardTier(0.15)).toBe("overview");
    expect(resolveCardTier(0.1)).toBe("overview");
  });
  it("full hysteresis: full stays until <.45; nonfull returns only at >=.55", () => {
    expect(resolveCardTier(0.46, "full")).toBe("full");
    expect(resolveCardTier(0.45, "full")).toBe("full");
    expect(resolveCardTier(0.4499, "full")).toBe("texture");
    expect(resolveCardTier(0.5499, "texture")).toBe("compact");
    expect(resolveCardTier(0.55, "texture")).toBe("full");
    expect(resolveCardTier(0.55, "compact")).toBe("full");
    expect(resolveCardTier(0.55, "overview")).toBe("full");
    expect(resolveCardTier(0.5, "compact")).toBe("compact");
    expect(resolveCardTier(0.5, "overview")).toBe("compact");
    expect(resolveCardTier(0.46, "full")).toBe("full");
  });
  it("lite hysteresis: compact >.45, texture (.15,.45], overview <=.15", () => {
    expect(resolveCardTier(0.4501, "texture")).toBe("compact");
    expect(resolveCardTier(0.45, "compact")).toBe("texture");
    expect(resolveCardTier(0.30, "compact")).toBe("texture");
    expect(resolveCardTier(0.16, "texture")).toBe("texture");
    expect(resolveCardTier(0.15, "texture")).toBe("overview");
    expect(resolveCardTier(0.15, "compact")).toBe("overview");
    expect(resolveCardTier(0.10, "texture")).toBe("overview");
  });
  it("overview hysteresis: enters <=.15, retains <=.20, exits only >.20", () => {
    expect(resolveCardTier(0.20, "overview")).toBe("overview");
    expect(resolveCardTier(0.18, "overview")).toBe("overview");
    expect(resolveCardTier(0.15, "overview")).toBe("overview");
    expect(resolveCardTier(0.2001, "overview")).toBe("texture");
    expect(resolveCardTier(0.3, "overview")).toBe("texture");
    expect(resolveCardTier(0.46, "overview")).toBe("compact");
    // a fresh lite state never gets overview hysteresis at >.15
    expect(resolveCardTier(0.20, "texture")).toBe("texture");
    expect(resolveCardTier(0.20, "compact")).toBe("texture");
  });
  it("survives 30 round trips through thresholds without drift", () => {
    const scales = [1, 0.55, 0.5, 0.45, 0.44, 0.3, 0.15, 0.1, 0.2, 0.21, 0.45, 0.55, 0.7];
    for (let round = 0; round < 30; round += 1) {
      let tier: CardRenderTier | undefined;
      let s = 1;
      tier = resolveCardTier(s, tier);
      expect(tier).toBe("full");
      for (let step = 0; step < 24; step += 1) {
        s = Math.max(0.05, s * 0.85);
        tier = resolveCardTier(s, tier);
      }
      expect(s).toBeLessThan(0.15);
      expect(tier).toBe("overview");
      for (let step = 0; step < 24; step += 1) {
        s = Math.min(1, s * 1.18);
        tier = resolveCardTier(s, tier);
      }
      expect(tier).toBe("full");
    }
    // explicit oscillating walk around thresholds
    for (let i = 0; i < 30; i += 1) {
      expect(resolveCardTier(0.44, "full")).toBe("texture");
      expect(resolveCardTier(0.54, "texture")).toBe("compact");
      expect(resolveCardTier(0.54, "compact")).toBe("compact");
      expect(resolveCardTier(0.56, "compact")).toBe("full");
    }
    for (let i = 0; i < 30; i += 1) {
      expect(resolveCardTier(0.15, "texture")).toBe("overview");
      expect(resolveCardTier(0.21, "overview")).toBe("texture");
      expect(resolveCardTier(0.2, "texture")).toBe("texture");
    }
  });
  it("treats non-finite / non-positive scale like safeScale (1)", () => {
    expect(resolveCardTier(Number.NaN, "full")).toBe("full");
    expect(resolveCardTier(0, "texture")).toBe("full");
    expect(resolveCardTier(-3, "compact")).toBe("full");
    expect(resolveCardTier(0, "full")).toBe("full");
  });
});
