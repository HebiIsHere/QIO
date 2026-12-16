import { afterEach, describe, expect, it, vi } from "vitest";
import { effectScope, ref } from "vue";

const mocks = vi.hoisted(() => ({
  rendererDispose: vi.fn(),
  rendererConstruct: vi.fn(),
}));

vi.mock("three", async (importOriginal) => {
  const actual = await importOriginal<typeof import("three")>();
  class FakeRenderer {
    capabilities = { getMaxAnisotropy: () => 1 };
    constructor() { mocks.rendererConstruct(); }
    setPixelRatio() {}
    setSize() {}
    setClearAlpha() {}
    render() {}
    dispose() { mocks.rendererDispose(); }
  }
  return { ...actual, WebGLRenderer: FakeRenderer };
});

import { usePlanetScene } from "../usePlanetScene";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  document.body.replaceChildren();
});

describe("usePlanetScene disposal lifecycle", () => {
  it("does not restart the render loop after the owning scope is disposed", () => {
    const raf = vi.fn(() => 1);
    const cancel = vi.fn();
    vi.stubGlobal("requestAnimationFrame", raf);
    vi.stubGlobal("cancelAnimationFrame", cancel);
    const scope = effectScope();
    const planet = scope.run(() => usePlanetScene({ value: null }))!;
    planet.requestFrame();
    expect(raf).toHaveBeenCalledTimes(1);
    scope.stop();
    expect(cancel).toHaveBeenCalledWith(1);
    raf.mockClear();
    planet.requestFrame();
    planet.setReveal(0.5);
    expect(raf).not.toHaveBeenCalled();
  });

  it("removes pointer listeners from the original canvas after the template ref is cleared", () => {
    const raf = vi.fn(() => 1);
    const cancel = vi.fn();
    vi.stubGlobal("requestAnimationFrame", raf);
    vi.stubGlobal("cancelAnimationFrame", cancel);
    const canvas = document.createElement("canvas");
    document.body.append(canvas);
    const remove = vi.spyOn(canvas, "removeEventListener");
    const canvasRef = ref<HTMLCanvasElement | null>(canvas);
    const scope = effectScope();
    const planet = scope.run(() => usePlanetScene(canvasRef))!;
    planet.init();
    expect(mocks.rendererConstruct).toHaveBeenCalledTimes(1);
    canvas.remove();
    canvasRef.value = null;
    planet.dispose();
    for (const name of ["pointerdown", "pointerup", "pointercancel", "pointermove", "pointerleave"]) {
      expect(remove.mock.calls.some(([type]) => type === name)).toBe(true);
    }
    expect(mocks.rendererDispose).toHaveBeenCalledTimes(1);
    planet.dispose();
    expect(mocks.rendererDispose).toHaveBeenCalledTimes(1);
    scope.stop();
  });

  it("allows manual dispose then init, but not after the owning scope stops", () => {
    const raf = vi.fn(() => 1);
    const cancel = vi.fn();
    vi.stubGlobal("requestAnimationFrame", raf);
    vi.stubGlobal("cancelAnimationFrame", cancel);
    const canvas = document.createElement("canvas");
    document.body.append(canvas);
    const canvasRef = ref<HTMLCanvasElement | null>(canvas);
    const scope = effectScope();
    const planet = scope.run(() => usePlanetScene(canvasRef))!;
    planet.init();
    expect(mocks.rendererConstruct).toHaveBeenCalledTimes(1);
    planet.dispose();
    expect(mocks.rendererDispose).toHaveBeenCalledTimes(1);
    planet.init();
    expect(mocks.rendererConstruct).toHaveBeenCalledTimes(2);
    scope.stop();
    expect(mocks.rendererDispose).toHaveBeenCalledTimes(2);
    planet.init();
    expect(mocks.rendererConstruct).toHaveBeenCalledTimes(2);
  });
});
