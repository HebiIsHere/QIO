/** Lead-owned ephemeral display state, scoped by board+card. Never persisted or sent to the server. */
export interface BoardViewStateEntry {
  autoDetail: boolean;
  detailDismissed: boolean;
  imageDetailOpen: boolean;
  /** Primary reading host: the card's `[data-im="card-body"]` in normal (non-expanded) state. */
  readingScrollTop: number;
  /**
   * Separate scroll tops for reading hosts whose DOM / layout differs from the primary
   * `.card-body` (expanded reading layout, or an inner real preview roller inside
   * CardInlinePreview). Keyed by a stable host id; absent until that host is actually
   * scrolled/remembered. Only numeric positions live here — never DOM references, never
   * attachment preview positions managed by savePreviewPosition().
   */
  readingHosts?: Record<string, number>;
}

/** Stable reading host ids. `body` maps to legacy `readingScrollTop` (primary host). */
export const READING_HOST_BODY = "body";
export const READING_HOST_BODY_READING = "body-reading";

/** Resolve the reading host id owned by a CardInlinePreview instance / renderer. */
export function previewReadingHost(scope: string, renderer: string): string {
  const cleanScope = String(scope || "inline").trim() || "inline";
  const cleanRenderer = String(renderer || "none").trim() || "none";
  return "preview:" + cleanScope + ":" + cleanRenderer;
}

function sanitizeScrollTop(value: unknown): number {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

/** Read a saved reading position. Primary `body` stays readable from `readingScrollTop`. */
export function readReadingScrollTop(entry: BoardViewStateEntry | undefined | null, host: string = READING_HOST_BODY): number {
  if (!entry) return 0;
  if (!host || host === READING_HOST_BODY) return sanitizeScrollTop(entry.readingScrollTop);
  return sanitizeScrollTop(entry.readingHosts?.[host]);
}

/** Same as readReadingScrollTop but distinguishes `never saved for this host` (undefined). */
export function readReadingScrollTopOptional(entry: BoardViewStateEntry | undefined | null, host: string): number | undefined {
  if (!entry) return undefined;
  if (!host || host === READING_HOST_BODY) return sanitizeScrollTop(entry.readingScrollTop);
  const value = entry.readingHosts?.[host];
  return typeof value === "number" && Number.isFinite(value) ? Math.max(0, value) : undefined;
}

/** Write a reading position into the ephemeral entry. Invalid/negative values clamp to 0. */
export function writeReadingScrollTop(entry: BoardViewStateEntry, host: string, top: number): void {
  const clean = sanitizeScrollTop(top);
  if (!host || host === READING_HOST_BODY) {
    entry.readingScrollTop = clean;
    return;
  }
  if (!entry.readingHosts) entry.readingHosts = {};
  entry.readingHosts[host] = clean;
}

export function createBoardViewStateStore(boardId: string) {
  const entries = new Map<string, BoardViewStateEntry>();
  let currentBoardId = boardId;
  function ensureEntry(): Map<string, BoardViewStateEntry> { return entries; }
  function makeEntry(): BoardViewStateEntry {
    return { autoDetail: false, detailDismissed: false, imageDetailOpen: false, readingScrollTop: 0 };
  }
  return {
    boardId: () => currentBoardId,
    get(cardId: string): BoardViewStateEntry | undefined { return entries.get(cardId); },
    ensure(cardId: string): BoardViewStateEntry {
      let item = entries.get(cardId);
      if (!item) { item = makeEntry(); entries.set(cardId, item); }
      return item;
    },
    setBoard(next: string): void { if (next === currentBoardId) return; entries.clear(); currentBoardId = next; },
    forgetCard(cardId: string): void { entries.delete(cardId); },
    clear(): void { entries.clear(); },
    size(): number { return entries.size; },
  };
}
export type BoardViewStateStore = ReturnType<typeof createBoardViewStateStore>;
