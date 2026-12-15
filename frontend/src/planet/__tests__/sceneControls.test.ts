import { PerspectiveCamera } from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createSceneControls } from "../sceneControls";

afterEach(() => {
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("记忆星球控制器生命周期", () => {
  it.each([false, true])("按住 Ctrl 离开时解绑原文档，画布提前移除 = %s", (detach) => {
    const canvas = document.createElement("canvas");
    document.body.append(canvas);
    const add = vi.spyOn(document, "addEventListener");
    const remove = vi.spyOn(document, "removeEventListener");
    const scene = createSceneControls(new PerspectiveCamera(), canvas);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Control" }));
    const registered = add.mock.calls.filter(([name]) => name === "keydown" || name === "keyup");
    expect(registered.map(([name]) => name)).toEqual(["keydown", "keyup"]);
    if (detach) canvas.remove();
    scene.dispose();
    for (const [name, listener] of registered) {
      expect(remove.mock.calls.some(([type, fn, opts]) =>
        name === type && listener === fn && (opts === true || (typeof opts === "object" && opts.capture)),
      )).toBe(true);
    }
    add.mockClear();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Control" }));
    expect(add.mock.calls.filter(([name]) => name === "keyup")).toHaveLength(0);
  });

  it("重新挂载时旧实例的清理不会关闭新实例", () => {
    const canvas = document.createElement("canvas");
    document.body.append(canvas);
    const scene = createSceneControls(new PerspectiveCamera(), canvas);
    scene.dispose();
    const next = createSceneControls(new PerspectiveCamera(), canvas);
    scene.dispose();
    const add = vi.spyOn(document, "addEventListener");
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Control" }));
    expect(add.mock.calls.filter(([name]) => name === "keyup")).toHaveLength(1);
    document.dispatchEvent(new KeyboardEvent("keyup", { key: "Control" }));
    next.dispose();
  });
});
