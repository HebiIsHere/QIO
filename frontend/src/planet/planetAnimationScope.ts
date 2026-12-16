/**
 * 星球转场用的可取消帧/定时器作用域。
 *
 * 页面卸载时只取消当前 rAF 不够：递归动画、等待下一帧的 Promise、
 * 以及 setTimeout 的续行都会继续持有旧组件闭包。这里统一登记，
 * dispose 时取消原生任务并让所有等待中的 Promise 正常结算。
 */
export type AnimationOutcome = "completed" | "cancelled";

export interface CancellableAnimation {
  cancel(): void;
  finished: Promise<AnimationOutcome>;
}

export interface AnimationEnvironment {
  requestFrame(callback: (now: number) => void): number;
  cancelFrame(id: number): void;
  setTimeout(callback: () => void, ms: number): ReturnType<typeof setTimeout>;
  clearTimeout(id: ReturnType<typeof setTimeout>): void;
}

const defaultEnvironment: AnimationEnvironment = {
  requestFrame: (callback) => requestAnimationFrame(callback),
  cancelFrame: (id) => cancelAnimationFrame(id),
  setTimeout: (callback, ms) => globalThis.setTimeout(callback, ms),
  clearTimeout: (id) => globalThis.clearTimeout(id),
};

export interface AnimationScope {
  readonly disposed: boolean;
  /** 调度一次回调；dispose 后不再调度，返回 0。 */
  requestFrame(callback: (now: number) => void): number;
  cancelFrame(id: number): void;
  /** 等待下一帧；取消时返回 null，Promise 正常结束。 */
  waitFrame(): Promise<number | null>;
  /** 可取消的定时等待；完成 true，取消 false。 */
  sleep(ms: number): Promise<boolean>;
  /** 逐帧动画：step 返回 true 继续，返回 false 完成。 */
  animate(step: (now: number) => boolean): CancellableAnimation;
  dispose(): void;
}

export function createAnimationScope(env: AnimationEnvironment = defaultEnvironment): AnimationScope {
  let disposed = false;
  const cancels = new Set<() => void>();
  const frameCancels = new Map<number, () => void>();

  function requestFrame(callback: (now: number) => void): number {
    if (disposed) return 0;
    let id = 0;
    let settled = false;
    const cancel = () => {
      if (settled) return;
      settled = true;
      cancels.delete(cancel);
      frameCancels.delete(id);
      env.cancelFrame(id);
    };
    id = env.requestFrame((now) => {
      if (settled || disposed) return;
      settled = true;
      cancels.delete(cancel);
      frameCancels.delete(id);
      callback(now);
    });
    if (!settled) { cancels.add(cancel); frameCancels.set(id, cancel); }
    return id;
  }

  function cancelFrame(id: number): void {
    if (!id) return;
    const cancel = frameCancels.get(id);
    if (cancel) cancel();
    else env.cancelFrame(id);
  }

  function waitFrame(): Promise<number | null> {
    if (disposed) return Promise.resolve(null);
    return new Promise((resolve) => {
      let settled = false;
      let id = 0;
      const finish = (value: number | null) => {
        if (settled) return;
        settled = true;
        cancels.delete(cancel);
        resolve(value);
      };
      const cancel = () => {
        if (settled) return;
        env.cancelFrame(id);
        finish(null);
      };
      id = env.requestFrame((now) => finish(disposed ? null : now));
      if (!settled) cancels.add(cancel);
    });
  }

  function sleep(ms: number): Promise<boolean> {
    if (disposed) return Promise.resolve(false);
    return new Promise((resolve) => {
      let settled = false;
      let id: ReturnType<typeof setTimeout> | undefined;
      const finish = (value: boolean) => {
        if (settled) return;
        settled = true;
        cancels.delete(cancel);
        resolve(value);
      };
      const cancel = () => {
        if (settled) return;
        if (id !== undefined) env.clearTimeout(id);
        finish(false);
      };
      id = env.setTimeout(() => finish(!disposed), Math.max(0, ms));
      if (!settled) cancels.add(cancel);
    });
  }

  function animate(step: (now: number) => boolean): CancellableAnimation {
    if (disposed) {
      return { cancel: () => {}, finished: Promise.resolve("cancelled") };
    }
    let rafId = 0;
    let settled = false;
    let resolveFinished!: (outcome: AnimationOutcome) => void;
    const finished = new Promise<AnimationOutcome>((resolve) => { resolveFinished = resolve; });
    const finish = (outcome: AnimationOutcome) => {
      if (settled) return;
      settled = true;
      cancels.delete(cancel);
      if (rafId) env.cancelFrame(rafId);
      rafId = 0;
      resolveFinished(outcome);
    };
    const cancel = () => finish("cancelled");
    const run = (now: number) => {
      rafId = 0;
      if (settled) return;
      if (disposed) { finish("cancelled"); return; }
      let keepGoing = false;
      try {
        keepGoing = step(now);
      } catch (error) {
        finish("cancelled");
        throw error;
      }
      if (settled) return;
      if (keepGoing) rafId = env.requestFrame(run);
      else finish("completed");
    };
    cancels.add(cancel);
    rafId = env.requestFrame(run);
    return { cancel, finished };
  }

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    for (const cancel of Array.from(cancels)) cancel();
    cancels.clear();
  }

  return {
    get disposed() { return disposed; },
    requestFrame, cancelFrame, waitFrame, sleep, animate, dispose,
  };
}
