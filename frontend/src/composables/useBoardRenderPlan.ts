/**
 * Reactive board render plan (Phase 3B frozen contract, Agent A).
 *
 * Thin Vue adapter over BoardRenderPlanTracker: reads caller-supplied getters
 * in one synchronous watchEffect, exposes readonly shallow refs backed by fresh
 * Sets, and owns no canvas/store/DOM. A boardId change resets retained state in
 * the tracker and the reserved group buffer. Manual dispose and caller scope
 * cleanup are idempotent; disposed reads return an empty plan.
 */
import {
  getCurrentInstance,
  getCurrentScope,
  onBeforeUnmount,
  onScopeDispose,
  readonly,
  shallowRef,
  watchEffect,
  type Ref,
} from "vue";
import { safeScale, visibleWorldRect, type Viewport, type ViewSize } from "../interactive/viewport";
import { cullGroupsByViewport } from "../interactive/render/viewportCulling";
import {
  BoardRenderPlanTracker,
  createBoardRenderPlan,
  type BoardRenderPlan,
  type BoardRenderPlanTrackerOptions,
  type RenderRect,
} from "../interactive/render/renderPlan";

export interface UseBoardRenderPlanOptions {
  boardId: () => string;
  cards: () => readonly RenderRect[];
  groups?: () => readonly RenderRect[];
  view: () => Viewport;
  viewportSize: () => ViewSize;
  pinnedCardIds?: () => ReadonlySet<string>;
  pinnedGroupIds?: () => ReadonlySet<string>;
  visibleLinkIds?: () => ReadonlySet<string>;
  tracker?: BoardRenderPlanTrackerOptions;
}

export interface BoardRenderPlanView {
  plan: Readonly<Ref<BoardRenderPlan>>;
  bufferedGroupIds: Readonly<Ref<ReadonlySet<string>>>;
  dispose(): void;
}

export function useBoardRenderPlan(options: UseBoardRenderPlanOptions): BoardRenderPlanView {
  const tracker = new BoardRenderPlanTracker(options.tracker);
  const plan = shallowRef<BoardRenderPlan>(createBoardRenderPlan());
  const bufferedGroups = shallowRef<ReadonlySet<string>>(new Set<string>());
  let groupBoardId: string | null = null;
  let retainedGroups: ReadonlySet<string> = new Set<string>();
  let disposed = false;

  function compute(): void {
    if (disposed) return;
    const boardId = options.boardId();
    const cards = options.cards();
    const groups = options.groups ? options.groups() : [];
    const view = options.view();
    const viewportSize = options.viewportSize();
    const pinnedCardIds = options.pinnedCardIds ? options.pinnedCardIds() : undefined;
    const pinnedGroupIds = options.pinnedGroupIds ? options.pinnedGroupIds() : undefined;
    const visibleLinkIds = options.visibleLinkIds ? options.visibleLinkIds() : undefined;
    plan.value = tracker.update({
      boardId,
      cards,
      groups,
      view,
      viewportSize,
      pinnedCardIds,
      pinnedGroupIds,
      visibleLinkIds,
    });
    if (groupBoardId !== boardId) {
      groupBoardId = boardId;
      retainedGroups = new Set<string>();
    }
    const groupResult = cullGroupsByViewport(groups, visibleWorldRect(view, viewportSize), safeScale(view.scale), {
      retained: retainedGroups,
      enterBufferPx: options.tracker?.enterBufferPx,
      exitBufferPx: options.tracker?.exitBufferPx,
    });
    retainedGroups = new Set<string>(groupResult.buffered);
    bufferedGroups.value = new Set<string>(groupResult.buffered);
  }

  const stop = watchEffect(compute, { flush: "sync" });

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    stop();
    tracker.dispose();
    retainedGroups = new Set<string>();
    groupBoardId = null;
    plan.value = createBoardRenderPlan();
    bufferedGroups.value = new Set<string>();
  }

  if (getCurrentScope()) onScopeDispose(dispose);
  if (getCurrentInstance()) onBeforeUnmount(dispose);

  return {
    plan: readonly(plan) as Readonly<Ref<BoardRenderPlan>>,
    bufferedGroupIds: readonly(bufferedGroups) as unknown as Readonly<Ref<ReadonlySet<string>>>,
    dispose,
  };
}