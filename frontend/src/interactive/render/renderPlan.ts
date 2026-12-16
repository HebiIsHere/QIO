/**
 * Pure board render-plan tracker (Phase 3B frozen contract, Agent A).
 *
 * Input: all board cards/groups with their real display world rects, the current
 * viewport and optional pins/visible links from other render modules.
 * Output: Sets deciding what to mount full or lightweight; never truncates or
 * reorders business collections. State is per tracker instance and per boardId.
 */
import {
  safeScale,
  visibleWorldRect,
  type Viewport,
  type ViewSize,
  type WorldRect,
} from "../viewport";
import { cullCardsByViewport, cullGroupsByViewport } from "./viewportCulling";

export interface BoardRenderPlan {
  visibleCardIds: ReadonlySet<string>;
  bufferedCardIds: ReadonlySet<string>;
  fullCardIds: ReadonlySet<string>;
  lightweightCardIds: ReadonlySet<string>;
  pinnedCardIds: ReadonlySet<string>;
  visibleGroupIds: ReadonlySet<string>;
  visibleLinkIds: ReadonlySet<string>;
}

export const FULL_EXIT_SCALE = 0.45;
export const FULL_ENTER_SCALE = 0.55;

export interface RenderRect {
  id: string;
  rect: WorldRect;
}

export interface BoardRenderPlanFrame {
  boardId: string;
  cards: readonly RenderRect[];
  groups?: readonly RenderRect[];
  view: Viewport;
  viewportSize: ViewSize;
  pinnedCardIds?: ReadonlySet<string>;
  pinnedGroupIds?: ReadonlySet<string>;
  visibleLinkIds?: ReadonlySet<string>;
}

export interface BoardRenderPlanTrackerOptions {
  enterBufferPx?: number;
  exitBufferPx?: number;
  fullEnterScale?: number;
  fullExitScale?: number;
}

function copySet(source?: ReadonlySet<string>): Set<string> {
  return new Set<string>(source ?? []);
}

function readonlySet(source?: ReadonlySet<string>): ReadonlySet<string> {
  const set = copySet(source);
  const deny = (): never => { throw new TypeError("BoardRenderPlan sets are read-only"); };
  Object.defineProperties(set, { add: { value: deny }, delete: { value: deny }, clear: { value: deny } });
  return set;
}

/** Create a fresh standalone plan; every set is a new copy independent of inputs. */
export function createBoardRenderPlan(overrides?: Partial<BoardRenderPlan>): BoardRenderPlan {
  return {
    visibleCardIds: readonlySet(overrides?.visibleCardIds),
    bufferedCardIds: readonlySet(overrides?.bufferedCardIds),
    fullCardIds: readonlySet(overrides?.fullCardIds),
    lightweightCardIds: readonlySet(overrides?.lightweightCardIds),
    pinnedCardIds: readonlySet(overrides?.pinnedCardIds),
    visibleGroupIds: readonlySet(overrides?.visibleGroupIds),
    visibleLinkIds: readonlySet(overrides?.visibleLinkIds),
  };
}

function threshold(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : fallback;
}

interface TierOptions {
  enterBufferPx?: number;
  exitBufferPx?: number;
  fullEnterScale: number;
  fullExitScale: number;
}

/**
 * Stateful per-instance hysteresis tracker. A full card enters at initial scale
 * >= exit threshold and remains full until scale < exit threshold; a lite card
 * can only recover full at scale >= enter threshold. Pins always stay full.
 * Buffer retention uses the previous buffered set of the same boardId only.
 */
export class BoardRenderPlanTracker {
  private readonly options: TierOptions;
  private boardId: string | null = null;
  private buffered: Set<string> = new Set<string>();
  private modes: Map<string, boolean> = new Map<string, boolean>(); // true = full-mode
  private disposed = false;

  constructor(options?: BoardRenderPlanTrackerOptions) {
    this.options = {
      enterBufferPx: options?.enterBufferPx,
      exitBufferPx: options?.exitBufferPx,
      fullEnterScale: threshold(options?.fullEnterScale, FULL_ENTER_SCALE),
      fullExitScale: threshold(options?.fullExitScale, FULL_EXIT_SCALE),
    };
  }

  update(frame: BoardRenderPlanFrame): BoardRenderPlan {
    if (this.disposed) return createBoardRenderPlan();
    if (this.boardId !== frame.boardId) {
      this.boardId = frame.boardId;
      this.buffered = new Set<string>();
      this.modes = new Map<string, boolean>();
    }
    const scale = safeScale(frame.view.scale);
    const viewWorld = visibleWorldRect(frame.view, frame.viewportSize);
    const pins = frame.pinnedCardIds;
    const cardResult = cullCardsByViewport(frame.cards, viewWorld, scale, {
      pins,
      retained: this.buffered,
      enterBufferPx: this.options.enterBufferPx,
      exitBufferPx: this.options.exitBufferPx,
    });
    // Internal copies only: the returned plan must never alias retained state.
    const buffered = new Set<string>(cardResult.buffered);
    const visible = new Set<string>(cardResult.visible);
    const pinned = new Set<string>(cardResult.pinned);
    const full = new Set<string>();
    const lightweight = new Set<string>();
    // Preserve the last full/lite mode for cards that are still in the frame even
    // while they are temporarily outside the mount buffer, so that a previously
    // lightweight card cannot jump back to full below the enter threshold just
    // because it was unmounted for a few pans. Dropped cards are forgotten.
    const present = new Set<string>();
    for (const item of frame.cards) present.add(item.id);
    const nextModes = new Map<string, boolean>();
    for (const [id, mode] of this.modes) {
      if (present.has(id)) nextModes.set(id, mode);
    }
    for (const id of buffered) {
      const isPinned = pinned.has(id);
      let fullMode: boolean;
      if (isPinned) {
        fullMode = true;
      } else {
        const previous = this.modes.get(id);
        if (previous === undefined) {
          fullMode = scale >= this.options.fullExitScale;
        } else if (previous) {
          fullMode = scale >= this.options.fullExitScale;
        } else {
          fullMode = scale >= this.options.fullEnterScale;
        }
      }
      nextModes.set(id, fullMode);
      if (fullMode) full.add(id);
      else lightweight.add(id);
    }
    const groups = frame.groups ?? [];
    const groupResult = cullGroupsByViewport(groups, viewWorld, scale, {
      enterBufferPx: this.options.enterBufferPx,
      exitBufferPx: this.options.exitBufferPx,
    });
    const visibleGroups = new Set<string>(groupResult.visible);
    const visibleLinks = readonlySet(frame.visibleLinkIds);
    this.buffered = buffered;
    this.modes = nextModes;
    return {
      visibleCardIds: readonlySet(visible),
      bufferedCardIds: readonlySet(buffered),
      fullCardIds: readonlySet(full),
      lightweightCardIds: readonlySet(lightweight),
      pinnedCardIds: readonlySet(pinned),
      visibleGroupIds: readonlySet(visibleGroups),
      visibleLinkIds: visibleLinks,
    };
  }

  reset(): void {
    this.boardId = null;
    this.buffered = new Set<string>();
    this.modes = new Map<string, boolean>();
  }

  dispose(): void {
    this.reset();
    this.disposed = true;
  }
}