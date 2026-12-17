/**
 * Reading scroll memory for a real scrolling host inside a board card (R2).
 *
 * Why this exists: the lite layer unmounts full cards at the 45%/55% handoff, so the
 * card DOM (and with it `.card-body` scrollTop) is destroyed and re-created. The board
 * keeps an ephemeral per-board+card entry (`boardViewState`), but nothing wrote or read
 * the reading position. This composable is that write/read path, with the invariants the
 * task book requires:
 *
 * - Never overwrite a valid saved position with `scrollTop = 0` while layout is unknown
 *   (`scrollHeight === 0` first measurement, fonts / images still loading).
 * - Keep retrying the restore across frames / resize / font loads / image decodes; when
 *   the content is finally laid out, apply the clamped position once.
 * - Never fight the user: as soon as a real wheel / pointer / key / touch reaches the
 *   host (or the user scrolls it), any pending restore is cancelled for good.
 * - Remember on real user scroll, before a structural switch, before remount/reuse and
 *   before unmount; never retain DOM references after dispose.
 * - Only in-memory, per-board ephemeral state: nothing here writes server data, and
 *   nothing here touches attachment preview positions (`savePreviewPosition` owns those).
 */

/** Minimal scroll host contract: satisfied by a real HTMLElement and by test doubles. */
export interface ReadingScrollHost {
  scrollTop: number;
  readonly scrollHeight: number;
  readonly clientHeight: number;
}

/** Ephemeral key/value memory, keyed by a stable reading-host id. */
export interface ReadingScrollMemory {
  /** Previously saved position for this host, or undefined when this host never saved one. */
  read(host: string): number | undefined;
  /** Persist a position for this host (clamped to a finite, non-negative number). */
  write(host: string, top: number): void;
}

export interface UseReadingScrollPositionOptions {
  /** Host element getter. Returns null when the host is not mounted (folded / editing). */
  host: () => ReadingScrollHost | null;
  /** Stable host id; changes when the reading structure changes (e.g. normal -> expanded). */
  hostKey: () => string;
  /** Ephemeral memory getter (board-scoped store adapter). */
  memory: () => ReadingScrollMemory | null;
  /** false while the real editor owns the surface (never read or write then). Default true. */
  active?: () => boolean;
  /** Optional environment hooks (tests inject deterministic scheduling). */
  scheduleFrame?: (run: () => void) => number | null;
  cancelFrame?: (id: number) => void;
  /** Max time budget for the restore retries. Default 2000ms. */
  restoreBudgetMs?: number;
}

export interface ReadingScrollController {
  /** Save the host's current scrollTop (no-op when there is no host / layout is unknown). */
  remember(): void;
  /** Cancel any in-flight restore, then restore the saved position for the current host. */
  restore(): void;
  /** Cancel an in-flight restore because the host is going away / structure is switching. */
  cancelPending(): void;
  /** Capture the old host under the previous key, then cancel its pending restore. */
  beforeHostChange(previousHostKey?: string): void;
  /** Mark that a user gesture took over the host: pending restores must not run again. */
  userTookOver(): void;
  /** Stop observing the current host (board switch / component reuse); forget dedupe state. */
  resetHost(): void;
  /** Persist, detach every listener/observer and drop DOM references. */
  dispose(): void;
  /** Test/debug view of the current restore state. */
  state(): { restoring: boolean; expected: number; applied: number; userOwned: boolean };
}

const DEFAULT_BUDGET_MS = 2000;
const MAX_FRAMES = 120;

function finiteTop(value: unknown): number {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function maxScrollTop(host: ReadingScrollHost): number {
  const total = Number(host.scrollHeight);
  const view = Number(host.clientHeight);
  if (!Number.isFinite(total) || !Number.isFinite(view)) return 0;
  return Math.max(0, total - view);
}

/**
 * Build a reading scroll controller for one card instance.
 *
 * The controller is intentionally imperative: BoardCard calls `remember()` on real scroll
 * and before structural changes, `restore()` after mount / structure switch, and
 * `dispose()` on unmount. Nothing is reactive except the memory store itself.
 */
export function useReadingScrollPosition(options: UseReadingScrollPositionOptions): ReadingScrollController {
  const budget = Math.max(0, Number(options.restoreBudgetMs ?? DEFAULT_BUDGET_MS) || 0);
  const scheduleFrame = options.scheduleFrame ?? ((run: () => void) => {
    if (typeof requestAnimationFrame === "function") return requestAnimationFrame(run);
    if (typeof setTimeout === "function") return setTimeout(run, 16) as unknown as number;
    run();
    return null;
  });
  const cancelFrame = options.cancelFrame ?? ((id: number) => {
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
    else if (typeof clearTimeout === "function") clearTimeout(id);
  });

  let disposed = false;
  let frameId: number | null = null;
  let frameCount = 0;
  let expected = 0;
  let applied = -1;
  let restoring = false;
  let userOwned = false;
  let startedAt = 0;
  let attached: ReadingScrollHost | null = null;
  let lastHostKey = "";
  let lastWriteTop = -1;
  let lastWriteKey = "";
  let observer: ResizeObserver | null = null;
  let onScroll: (() => void) | null = null;
  let onUserInput: (() => void) | null = null;
  let onImageLoad: ((event: Event) => void) | null = null;

  function active(): boolean {
    return !disposed && (options.active ? options.active() : true);
  }

  function now(): number {
    return typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now();
  }

  function cancelLoop(): void {
    if (frameId !== null) {
      try { cancelFrame(frameId); } catch { /* frame already gone */ }
      frameId = null;
    }
  }

  function detachHost(): void {
    const host = attached;
    if (!host) return;
    const element = host as unknown as HTMLElement;
    try {
      if (typeof element.removeEventListener === "function") {
        if (onScroll) element.removeEventListener("scroll", onScroll);
        if (onImageLoad) element.removeEventListener("load", onImageLoad, true);
        if (onUserInput) {
          element.removeEventListener("wheel", onUserInput);
          element.removeEventListener("pointerdown", onUserInput);
          element.removeEventListener("keydown", onUserInput);
          element.removeEventListener("touchstart", onUserInput);
        }
      }
    } catch { /* best effort detach */ }
    try { observer?.disconnect(); } catch { /* ignore */ }
    observer = null;
    attached = null;
  }

  function bindHost(host: ReadingScrollHost | null): void {
    if (host === attached) return;
    detachHost();
    if (!host) return;
    const element = host as unknown as HTMLElement;
    attached = host;
    onUserInput = () => {
      // Any real wheel / pointer / key / touch on this host means the user is driving.
      // Pending restore retries stop for good; the user position is what gets remembered.
      userOwned = true;
      finishRestore();
    };
    onScroll = () => {
      // Programmatic restore also fires scroll: only remember real positions after it.
      if (restoring) {
        if (applied >= 0 && Math.abs(finiteTop(host.scrollTop) - applied) <= 0.5) return;
        // The host moved to another top while a restore was still being retried: the
        // user (or the page) took over; stop retrying so we never fight that scroll.
        userOwned = true;
        finishRestore();
      }
      if (!active()) return;
      remember();
    };
    onImageLoad = (event: Event) => {
      const target = event.target as Element | null;
      if (target && target.tagName === "IMG") scheduleRestoreRetry();
    };
    try {
      if (typeof element.addEventListener === "function") {
        element.addEventListener("scroll", onScroll, { passive: true });
        element.addEventListener("load", onImageLoad, true);
        element.addEventListener("wheel", onUserInput, { passive: true });
        element.addEventListener("pointerdown", onUserInput, { passive: true });
        element.addEventListener("keydown", onUserInput);
        element.addEventListener("touchstart", onUserInput, { passive: true });
      }
      if (typeof ResizeObserver === "function") {
        observer = new ResizeObserver(() => { if (restoring) scheduleRestoreRetry(); });
        observer.observe(element);
      }
    } catch { /* environment without DOM events: memory still works */ }
  }


  function writeMemory(hostKey: string, top: number): void {
    const memory = options.memory();
    if (!memory) return;
    const clean = finiteTop(top);
    if (clean === lastWriteTop && hostKey === lastWriteKey) return;
    memory.write(hostKey, clean);
    lastWriteTop = clean;
    lastWriteKey = hostKey;
  }

  function writeCurrent(host: ReadingScrollHost, hostKey: string): void {
    const top = finiteTop(host.scrollTop);
    const maxTop = maxScrollTop(host);
    // Layout not ready (scrollHeight === 0, e.g. first frame / hidden card): a 0 here is
    // "unknown", not "the user is at the top" — never overwrite a valid saved position.
    if (maxTop <= 0 && top <= 0) return;
    writeMemory(hostKey, top);
  }

  function remember(): void {
    const host = options.host();
    if (!host) return;
    if (!active()) return;
    // Observe the real host even when no restore was requested (e.g. first mounted card
    // the user scrolls before leaving it); otherwise its real scroll events would be lost.
    bindHost(host);
    writeCurrent(host, options.hostKey());
  }

  function scheduleRestoreRetry(): void {
    if (!restoring || disposed) return;
    if (frameId !== null) return;
    frameId = scheduleFrame(() => {
      frameId = null;
      attemptRestore();
    });
  }

  function finishRestore(): void {
    restoring = false;
    cancelLoop();
  }

  function attemptRestore(): void {
    if (!restoring || disposed) return;
    if (!active()) { finishRestore(); return; }
    if (userOwned) { finishRestore(); return; }
    const host = options.host();
    if (!host) {
      // Host not mounted yet (next tick / structure switch): retry within the budget.
      if (frameCount >= MAX_FRAMES || now() - startedAt > budget) { finishRestore(); return; }
      frameCount += 1;
      scheduleRestoreRetry();
      return;
    }
    bindHost(host);
    const maxTop = maxScrollTop(host);
    // `expected === 0` restores to the top as soon as the host exists; a positive value
    // needs a laid-out host before it can be applied (otherwise it would be clamped to 0
    // and the saved position lost).
    if (expected > 0 && maxTop <= 0) {
      if (frameCount >= MAX_FRAMES || now() - startedAt > budget) { finishRestore(); return; }
      frameCount += 1;
      scheduleRestoreRetry();
      return;
    }
    const target = Math.min(expected, maxTop);
    try {
      if (Math.abs(finiteTop(host.scrollTop) - target) > 0.5) host.scrollTop = target;
    } catch { finishRestore(); return; }
    applied = target;
    finishRestore();
  }

  function restore(): void {
    if (disposed) return;
    cancelLoop();
    if (!active()) return;
    const memory = options.memory();
    if (!memory) return;
    // Observe the mounted host even when it has no saved position yet, so the user's
    // first real scroll is remembered before any remount / handoff.
    const mounted = options.host();
    if (mounted) bindHost(mounted);
    const key = options.hostKey();
    const saved = memory.read(key);
    if (saved === undefined) {
      restoring = false;
      // No saved position for this host/card/board yet: a fresh host is already at the top.
      // If the DOM was reused from another card/board (same element, old scrollTop), reset it
      // so one card's reading position can never leak into another.
      if (mounted && finiteTop(mounted.scrollTop) > 0.5) {
        try { mounted.scrollTop = 0; } catch { /* ignore */ }
      }
      return;
    }
    expected = finiteTop(saved);
    applied = -1;
    restoring = true;
    userOwned = false;
    frameCount = 0;
    startedAt = now();
    lastHostKey = key;
    attemptRestore();
  }

  function cancelPending(): void {
    finishRestore();
  }

  /**
   * Structure switch: capture the old host under the given previous host key BEFORE the
   * DOM / key changes, then cancel any pending restore for the old structure.
   */
  function beforeHostChange(previousHostKey?: string): void {
    const host = options.host();
    if (host && active()) writeCurrent(host, previousHostKey ?? options.hostKey());
    cancelPending();
  }

  function userTookOver(): void {
    userOwned = true;
    finishRestore();
  }

  /** Drop the observed host (board switch / reuse): old DOM must not write into the new memory. */
  function resetHost(): void {
    finishRestore();
    detachHost();
    userOwned = false;
    lastWriteTop = -1;
    lastWriteKey = "";
  }

  function dispose(): void {
    if (disposed) return;
    remember();
    disposed = true;
    finishRestore();
    detachHost();
    onUserInput = null;
    onScroll = null;
    onImageLoad = null;
    lastHostKey = "";
  }

  return {
    remember,
    restore,
    cancelPending,
    beforeHostChange,
    resetHost,
    userTookOver,
    dispose,
    state: () => ({ restoring, expected, applied, userOwned }),
  };
}
