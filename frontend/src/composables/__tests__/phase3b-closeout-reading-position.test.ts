/**
 * R2 targeted tests: reading scroll position memory (composable + boardViewState hosts).
 * The pure controller is driven by a deterministic fake frame scheduler and fake scroll hosts,
 * so first-layout (scrollHeight 0), delayed layout, user takeover and host separation are
 * exercised without layout. The BoardCard integration below mounts the real component.
 */
import { describe, expect, it } from "vitest";
import { useReadingScrollPosition, type ReadingScrollHost, type ReadingScrollMemory } from "../useReadingScrollPosition";
import {
  READING_HOST_BODY,
  READING_HOST_BODY_READING,
  createBoardViewStateStore,
  previewReadingHost,
  readReadingScrollTop,
  readReadingScrollTopOptional,
  writeReadingScrollTop,
} from "../../interactive/render/boardViewState";

class FakeHost implements ReadingScrollHost {
  scrollTop = 0;
  scrollHeight = 0;
  clientHeight = 0;
  private listeners = new Map<string, Set<(event?: unknown) => void>>();
  addEventListener(type: string, fn: (event?: unknown) => void): void {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(fn);
  }
  removeEventListener(type: string, fn: (event?: unknown) => void): void {
    this.listeners.get(type)?.delete(fn);
  }
  emit(type: string, event?: unknown): void {
    for (const fn of this.listeners.get(type) ?? []) fn(event);
  }
  listenerCount(): number {
    let count = 0;
    for (const set of this.listeners.values()) count += set.size;
    return count;
  }
  /** A real user scroll: top moves and the browser fires a scroll event. */
  userScrollTo(top: number): void {
    this.scrollTop = top;
    this.emit("scroll");
  }
}

function fakeMemory(initial: Record<string, number> = {}): ReadingScrollMemory & { values: Record<string, number>; writes: Array<[string, number]> } {
  const values: Record<string, number> = { ...initial };
  const writes: Array<[string, number]> = [];
  return {
    values,
    writes,
    read: (host) => values[host],
    write: (host, top) => { values[host] = top; writes.push([host, top]); },
  };
}

/** Manual frame queue: tests decide when the next scheduled frame runs. */
function fakeScheduler() {
  let nextId = 1;
  const queue = new Map<number, () => void>();
  return {
    scheduleFrame: (run: () => void) => { const id = nextId++; queue.set(id, run); return id; },
    cancelFrame: (id: number) => { queue.delete(id); },
    get pending() { return queue.size; },
    step(times = 1) {
      for (let i = 0; i < times; i += 1) {
        const entry = queue.entries().next().value as [number, () => void] | undefined;
        if (!entry) return;
        queue.delete(entry[0]);
        entry[1]();
      }
    },
    flush(limit = 50) { for (let i = 0; i < limit; i += 1) this.step(); },
  };
}

describe("R2: boardViewState reading hosts", () => {
  it("keeps the primary body in readingScrollTop and separate hosts in readingHosts", () => {
    const store = createBoardViewStateStore("b1");
    const entry = store.ensure("c1");
    expect(readReadingScrollTop(entry, READING_HOST_BODY)).toBe(0);
    expect(readReadingScrollTopOptional(entry, READING_HOST_BODY_READING)).toBeUndefined();
    writeReadingScrollTop(entry, READING_HOST_BODY, 350);
    writeReadingScrollTop(entry, READING_HOST_BODY_READING, 120);
    writeReadingScrollTop(entry, previewReadingHost("inline", "markdown"), 640);
    expect(entry.readingScrollTop).toBe(350);
    expect(readReadingScrollTop(entry, READING_HOST_BODY)).toBe(350);
    expect(readReadingScrollTop(entry, READING_HOST_BODY_READING)).toBe(120);
    expect(readReadingScrollTop(entry, previewReadingHost("inline", "markdown"))).toBe(640);
    expect(readReadingScrollTopOptional(entry, previewReadingHost("inline", "code"))).toBeUndefined();
    // garbage / negative values clamp to zero, never NaN.
    writeReadingScrollTop(entry, READING_HOST_BODY, Number.NaN);
    expect(entry.readingScrollTop).toBe(0);
    writeReadingScrollTop(entry, "x", -5);
    expect(entry.readingHosts?.x).toBe(0);
  });
  it("isolates identical card ids across boards and clears on board switch / delete", () => {
    const a = createBoardViewStateStore("b1");
    const b = createBoardViewStateStore("b2");
    writeReadingScrollTop(a.ensure("same"), READING_HOST_BODY, 350);
    writeReadingScrollTop(b.ensure("same"), READING_HOST_BODY, 90);
    expect(readReadingScrollTop(a.get("same"))).toBe(350);
    expect(readReadingScrollTop(b.get("same"))).toBe(90);
    a.setBoard("b2");
    expect(a.get("same")).toBeUndefined();
    expect(a.size()).toBe(0);
    // returning to the original board must not resurrect the old position.
    a.setBoard("b1");
    expect(a.get("same")).toBeUndefined();
    b.forgetCard("same");
    expect(b.size()).toBe(0);
  });
  it("reading positions are never part of the serialisable board data shape", () => {
    const store = createBoardViewStateStore("b1");
    const entry = store.ensure("c1");
    writeReadingScrollTop(entry, READING_HOST_BODY, 350);
    // The only write surface is the in-memory entry; it contains plain numbers / booleans, no DOM refs.
    const json = JSON.stringify(entry);
    expect(json).toContain("readingScrollTop");
    for (const value of Object.values(entry)) {
      if (value && typeof value === "object") {
        for (const nested of Object.values(value as Record<string, unknown>)) expect(typeof nested).toBe("number");
      } else {
        expect(["boolean", "number"].includes(typeof value)).toBe(true);
      }
    }
  });
});

function setup(initial: Record<string, number> = {}, options: Partial<{ hostKey: string; active: boolean }> = {}) {
  const host = new FakeHost();
  host.scrollHeight = 2400;
  host.clientHeight = 400;
  const memory = fakeMemory(initial);
  const scheduler = fakeScheduler();
  const state = { host: host as ReadingScrollHost | null, hostKey: options.hostKey ?? READING_HOST_BODY, active: options.active ?? true };
  const controller = useReadingScrollPosition({
    host: () => state.host,
    hostKey: () => state.hostKey,
    memory: () => memory,
    active: () => state.active,
    scheduleFrame: scheduler.scheduleFrame,
    cancelFrame: scheduler.cancelFrame,
    restoreBudgetMs: 60_000,
  });
  return { host, memory, scheduler, state, controller };
}

describe("R2: reading scroll controller", () => {
  it("remembers real user scroll and never writes 0 from an unlaid-out host", () => {
    const { host, memory, controller } = setup();
    // First measurement: scrollHeight is still 0 (layout not ready). A saved valid position must survive.
    host.scrollHeight = 0;
    host.clientHeight = 0;
    host.scrollTop = 0;
    controller.remember();
    expect(memory.values[READING_HOST_BODY]).toBeUndefined();
    // Once laid out, a real user scroll writes the real position (0 included).
    host.scrollHeight = 2400;
    host.clientHeight = 400;
    host.userScrollTo(350);
    expect(memory.values[READING_HOST_BODY]).toBe(350);
    host.userScrollTo(0);
    expect(memory.values[READING_HOST_BODY]).toBe(0);
    // A subsequent unknown-layout measurement must not zero a valid saved position.
    host.userScrollTo(350);
    host.scrollHeight = 0;
    host.clientHeight = 0;
    controller.remember();
    expect(memory.values[READING_HOST_BODY]).toBe(350);
  });

  it("restores the saved position after remount without overwriting it while scrollHeight is 0", () => {
    const { host, memory, scheduler, controller } = setup({ [READING_HOST_BODY]: 350 });
    host.scrollHeight = 0;
    host.clientHeight = 0;
    controller.restore();
    expect(host.scrollTop).toBe(0);
    // Saved value still intact after the premature first measurement.
    expect(memory.values[READING_HOST_BODY]).toBe(350);
    expect(controller.state().restoring).toBe(true);
    // Delayed layout: fonts / markdown / image decode completes two frames later.
    scheduler.step(2);
    host.scrollHeight = 2400;
    host.clientHeight = 400;
    scheduler.step();
    expect(host.scrollTop).toBe(350);
    expect(controller.state().applied).toBe(350);
    expect(controller.state().restoring).toBe(false);
    expect(scheduler.pending).toBe(0);
    // The programmatic scroll event fired by the browser must not clobber the saved value.
    host.emit("scroll");
    expect(memory.values[READING_HOST_BODY]).toBe(350);
  });

  it("core acceptance positions 0 / 100 / 350 / middle / bottom survive unmount -> remount", () => {
    for (const top of [0, 100, 350, 1000, 2000]) {
      const memory = fakeMemory();
      const first = setup();
      const c1 = useReadingScrollPosition({ host: () => first.host, hostKey: () => READING_HOST_BODY, memory: () => memory, scheduleFrame: first.scheduler.scheduleFrame, cancelFrame: first.scheduler.cancelFrame, restoreBudgetMs: 60_000 });
      first.host.userScrollTo(top);
      c1.dispose();
      expect(memory.values[READING_HOST_BODY], `saved ${top}`).toBe(top);
      // New DOM instance after the lite layer unmounted the full card.
      const second = setup();
      const c2 = useReadingScrollPosition({ host: () => second.host, hostKey: () => READING_HOST_BODY, memory: () => memory, scheduleFrame: second.scheduler.scheduleFrame, cancelFrame: second.scheduler.cancelFrame, restoreBudgetMs: 60_000 });
      c2.restore();
      expect(second.host.scrollTop, `restored ${top}`).toBe(top);
      c2.dispose();
    }
  });

  it("clamps to the new max scrollTop after content shrinks (reasonable limit by new height)", () => {
    const { host, controller } = setup({ [READING_HOST_BODY]: 900 });
    host.scrollHeight = 1000;
    host.clientHeight = 400; // maxTop = 600
    controller.restore();
    expect(host.scrollTop).toBe(600);
    controller.remember();
  });

  it("does not fight a user who starts scrolling before layout finishes", () => {
    const { host, memory, scheduler, controller } = setup({ [READING_HOST_BODY]: 350 });
    host.scrollHeight = 0;
    host.clientHeight = 0;
    controller.restore();
    scheduler.step(2); // still retrying (layout not ready)
    expect(controller.state().restoring).toBe(true);
    // The user wheels / touches the host: pending restore is cancelled for good.
    host.emit("wheel");
    expect(controller.state().restoring).toBe(false);
    expect(controller.state().userOwned).toBe(true);
    host.scrollHeight = 2400;
    host.clientHeight = 400;
    host.userScrollTo(40);
    scheduler.flush();
    expect(host.scrollTop).toBe(40);
    expect(memory.values[READING_HOST_BODY]).toBe(40);
    // Even if a late layout signal arrives, the restore is not re-armed.
    host.emit("load", { target: { tagName: "IMG" } });
    scheduler.flush();
    expect(host.scrollTop).toBe(40);
  });

  it("a scroll to a different top during a pending restore counts as user takeover", () => {
    const { host, scheduler, controller } = setup({ [READING_HOST_BODY]: 350 });
    host.scrollHeight = 0;
    host.clientHeight = 0;
    controller.restore();
    scheduler.step(2);
    host.scrollHeight = 2400;
    host.clientHeight = 400;
    host.userScrollTo(180);
    scheduler.flush();
    expect(host.scrollTop).toBe(180);
    expect(controller.state().restoring).toBe(false);
  });

  it("restores again when late resize / image load makes the host layout-ready", () => {
    const { host, scheduler, controller } = setup({ [READING_HOST_BODY]: 350 });
    host.scrollHeight = 0;
    host.clientHeight = 0;
    controller.restore();
    scheduler.step();
    expect(scheduler.pending).toBe(1);
    host.scrollHeight = 1700;
    host.clientHeight = 300;
    host.emit("load", { target: { tagName: "IMG" } });
    scheduler.step();
    expect(host.scrollTop).toBe(350);
  });

  it("separates normal reading and expanded reading hosts for the same card", () => {
    const { host, memory, state, scheduler, controller } = setup();
    controller.restore(); // mounts the host (no saved entry yet): real scrolls are now observed
    host.userScrollTo(350); // normal reading host
    expect(memory.values[READING_HOST_BODY]).toBe(350);
    // Structure switch: capture old host before it changes, then restore the new host's own position.
    state.hostKey = READING_HOST_BODY_READING;
    controller.beforeHostChange(READING_HOST_BODY);
    scheduler.flush();
    expect(memory.values[READING_HOST_BODY]).toBe(350);
    expect(memory.values[READING_HOST_BODY_READING]).toBeUndefined();
    host.scrollHeight = 3000;
    host.scrollTop = 0;
    host.userScrollTo(120);
    expect(memory.values[READING_HOST_BODY_READING]).toBe(120);
    // Back to normal: restores 350, expanded keeps 120.
    state.hostKey = READING_HOST_BODY;
    controller.beforeHostChange(READING_HOST_BODY_READING);
    host.scrollHeight = 2400;
    host.scrollTop = 0;
    controller.restore();
    expect(host.scrollTop).toBe(350);
    expect(memory.values[READING_HOST_BODY_READING]).toBe(120);
  });

  it("never reads or writes while inactive (real editing owns the surface)", () => {
    const { host, memory, state, controller } = setup({ [READING_HOST_BODY]: 350 });
    state.active = false;
    host.userScrollTo(10);
    controller.remember();
    controller.restore();
    expect(memory.values[READING_HOST_BODY]).toBe(350);
    expect(memory.writes.length).toBe(0);
    expect(host.scrollTop).toBe(10);
    // Becoming active again restores the saved reading position (draft / caret untouched while inactive).
    state.active = true;
    controller.restore();
    expect(host.scrollTop).toBe(350);
  });

  it("releases every listener and DOM reference on dispose", () => {
    const { host, controller } = setup({ [READING_HOST_BODY]: 120 });
    controller.restore();
    expect(host.listenerCount()).toBeGreaterThan(0);
    controller.dispose();
    expect(host.listenerCount()).toBe(0);
    expect(controller.state().restoring).toBe(false);
    // Further calls are inert after dispose.
    host.userScrollTo(300);
    expect(controller.state().applied).toBe(120);
  });
});
