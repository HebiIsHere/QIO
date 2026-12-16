import { describe, expect, it } from "vitest";
import { createAnimationScope, type AnimationEnvironment } from "../planetAnimationScope";

function fakeEnvironment() {
  let nextId = 1;
  const frames = new Map<number, (now: number) => void>();
  const timers = new Map<number, () => void>();
  const env: AnimationEnvironment = {
    requestFrame(callback) { const id = nextId++; frames.set(id, callback); return id; },
    cancelFrame(id) { frames.delete(id); },
    setTimeout(callback) { const id = nextId++; timers.set(id, callback); return id as unknown as ReturnType<typeof setTimeout>; },
    clearTimeout(id) { timers.delete(id as unknown as number); },
  };
  return {
    env, frames, timers,
    frame(now: number) { const entries = [...frames.entries()]; frames.clear(); for (const [, cb] of entries) cb(now); },
    timer(id: number) { const cb = timers.get(id); timers.delete(id); cb?.(); },
  };
}

describe("planet animation scope", () => {
  it("completes a frame animation and stops scheduling", async () => {
    const f = fakeEnvironment();
    const scope = createAnimationScope(f.env);
    const seen: number[] = [];
    const animation = scope.animate((now) => { seen.push(now); return now < 20; });
    expect(f.frames.size).toBe(1);
    f.frame(10);
    expect(f.frames.size).toBe(1);
    f.frame(20);
    expect(f.frames.size).toBe(0);
    await expect(animation.finished).resolves.toBe("completed");
    expect(seen).toEqual([10, 20]);
  });

  it("cancel removes pending frames and settles finished", async () => {
    const f = fakeEnvironment();
    const scope = createAnimationScope(f.env);
    let calls = 0;
    const animation = scope.animate(() => { calls += 1; return true; });
    animation.cancel();
    animation.cancel();
    expect(f.frames.size).toBe(0);
    await expect(animation.finished).resolves.toBe("cancelled");
    expect(calls).toBe(0);
  });

  it("dispose cancels frames and timers and settles pending promises", async () => {
    const f = fakeEnvironment();
    const scope = createAnimationScope(f.env);
    const animation = scope.animate(() => true);
    const waiting = scope.waitFrame();
    const sleeping = scope.sleep(500);
    expect(f.frames.size).toBe(2);
    expect(f.timers.size).toBe(1);
    scope.dispose();
    scope.dispose();
    expect(scope.disposed).toBe(true);
    expect(f.frames.size).toBe(0);
    expect(f.timers.size).toBe(0);
    await expect(animation.finished).resolves.toBe("cancelled");
    await expect(waiting).resolves.toBeNull();
    await expect(sleeping).resolves.toBe(false);
    expect(scope.requestFrame(() => {})).toBe(0);
    await expect(scope.waitFrame()).resolves.toBeNull();
    await expect(scope.sleep(10)).resolves.toBe(false);
    await expect(scope.animate(() => true).finished).resolves.toBe("cancelled");
  });

  it("waitFrame and sleep complete normally", async () => {
    const f = fakeEnvironment();
    const scope = createAnimationScope(f.env);
    const waiting = scope.waitFrame();
    const sleeping = scope.sleep(25);
    const timerId = [...f.timers.keys()][0];
    f.timer(timerId);
    await expect(sleeping).resolves.toBe(true);
    f.frame(123);
    await expect(waiting).resolves.toBe(123);
    expect(f.frames.size).toBe(0);
    expect(f.timers.size).toBe(0);
  });
});
