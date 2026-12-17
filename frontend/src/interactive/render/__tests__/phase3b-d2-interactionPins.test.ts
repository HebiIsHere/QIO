import { describe, expect, it } from "vitest";
import { INTERACTION_PIN_KINDS, clearInteractionPins, createInteractionPins, isInteractionPinCard, pinCardIds, removeInteractionPinCard, setInteractionPin, type InteractionPins } from "../interactionPins";

describe("interactionPins", () => {
  it("creates nine independent sets and pins each kind", () => {
    const pins: InteractionPins = createInteractionPins();
    expect(INTERACTION_PIN_KINDS).toEqual(["activation", "editing", "dragging", "resizing", "composing", "menuOwners", "pendingFocus", "activePreview", "connecting", "conflict"]);
    expect(Object.keys(pins)).toEqual([...INTERACTION_PIN_KINDS]);
    for (const kind of INTERACTION_PIN_KINDS) {
      expect(pins[kind]).toBeInstanceOf(Set);
      setInteractionPin(pins, kind, "card-" + kind, true);
      expect(pins[kind].has("card-" + kind)).toBe(true);
      expect(pins[kind].size).toBe(1);
    }
    expect(pins.conflict.has("card-conflict")).toBe(true);
    expect(pins.connecting.has("card-connecting")).toBe(true);
    expect(pinCardIds(pins).size).toBe(10);
    // 同一张卡多个种类，并集去重。
    setInteractionPin(pins, "editing", "shared", true);
    setInteractionPin(pins, "conflict", "shared", true);
    const all = pinCardIds(pins);
    expect(all.size).toBe(11);
    expect(all.has("shared")).toBe(true);
    expect(isInteractionPinCard(pins, "shared")).toBe(true);
  });

  it("union is read-only and detaches from internal state", () => {
    const pins = createInteractionPins();
    setInteractionPin(pins, "editing", "a", true);
    const union = pinCardIds(pins);
    expect(union.size).toBe(1);
    (union as unknown as Set<string>).add("fake");
    expect(pinCardIds(pins).has("fake")).toBe(false);
    expect(pins.editing.has("fake")).toBe(false);
    setInteractionPin(pins, "dragging", "b", true);
    expect(union.has("b")).toBe(false);
    expect(pinCardIds(pins).has("b")).toBe(true);
    clearInteractionPins(pins);
    expect(pinCardIds(pins).size).toBe(0);
    // 原 set 引用被清空而不是被替换。
    expect(union.size).toBe(2);
  });

  it("removes a card from every kind, and clearing is idempotent", () => {
    const pins = createInteractionPins();
    setInteractionPin(pins, "editing", "a", true);
    setInteractionPin(pins, "menuOwners", "a", true);
    setInteractionPin(pins, "conflict", "a", true);
    setInteractionPin(pins, "conflict", "b", true);
    removeInteractionPinCard(pins, "a");
    expect(pinCardIds(pins)).toEqual(new Set(["b"]));
    clearInteractionPins(pins);
    clearInteractionPins(pins);
    expect(pinCardIds(pins).size).toBe(0);
  });

  it("ignores empty, whitespace and non-string ids and keeps non-pinned cards out", () => {
    const pins = createInteractionPins();
    setInteractionPin(pins, "editing", "", true);
    setInteractionPin(pins, "editing", "   ", true);
    setInteractionPin(pins, "editing", undefined as unknown as string, true);
    setInteractionPin(pins, "editing", null as unknown as string, true);
    setInteractionPin(pins, "notAKind" as never, "a", true);
    expect(pinCardIds(pins).size).toBe(0);
    expect(isInteractionPinCard(pins, "")).toBe(false);
    // 普通多选：从未 set，不 pin。
    const selection = new Set(["a", "b"]);
    expect(pinCardIds(pins).has("a")).toBe(false);
    expect(selection.size).toBe(2);
    setInteractionPin(pins, "editing", "a", true);
    setInteractionPin(pins, "editing", "a", false);
    expect(pins.editing.has("a")).toBe(false);
    removeInteractionPinCard(pins, "");
    expect(pinCardIds(pins).size).toBe(0);
  });
});
