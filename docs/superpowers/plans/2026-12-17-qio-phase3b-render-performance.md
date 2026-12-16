# QIO Phase 3B render-layer implementation plan

> Execution method selected by the user's task book: subagent-driven development with six independent worktrees and Lead integration. Contract: docs/performance/phase3b-contract.md.
**Goal:** keep every in-view card detectable while limiting mounted Vue components and expensive content initialization to bounded work; preserve all data and interactions.
**Architecture:** pure render modules + one shared Canvas2D layer + Lead-owned BoardCanvas wiring; independent acceptance and measurement in separate worktrees.
**Tech stack:** Vue 3, TypeScript, Vitest, Canvas2D, existing Vite/Tauri Release/WebView2.
**Spec:** user task book; frozen API contract in docs/performance/phase3b-contract.md.

## Global constraints
- Baseline 940f95fd2779a7eab06fac6c712c61b68ed4c18a; publish only perf/qio-038-phase3b; every commit [skip ci]; no full tests/CI, no dependency/backend/db/CI modifications.
- Full data collections live() remain business truth; no fixed total cap; scale never writes business state; preserve 420/280→360/240 and image detail rules.
- Normal visual and wheel sensitivity unchanged; tokens only; no hard-coded colors; no fake optimization via visibility:hidden.

## Workstreams and file ownership
| Stream | Worktree branch | Owned deliverables | Integration boundary |
|---|---|---|---|
| Lead | current | BoardCanvas.vue, BoardCard.vue wiring, final docs, data | sole canvas integrator |
| A | phase3b-a | viewportCulling, spatialIndex, renderPlan, useBoardRenderPlan | pure plan + tracker |
| B | phase3b-b | LOD, visual model/text texture, cardFrameGeometry, tokens, cache, painter, BoardLiteLayer | single shared Canvas; only frame extraction in BoardCard |
| C | phase3b-c | thumbnailCache, attachmentScheduler, displayReceipt; optional preview prop | structural image provider |
| D | phase3b-d | linkCulling, interactionPins, wheelZoomQueue, useBoardViewportSize | no canvas edits |
| E | phase3b-e | independent tests/visual acceptance | no production code |
| F | phase3b-f | independent harness, baseline/optimized/desktop/memory data | no production code |

## Task sequence
- [ ] Task 1: create six worktrees and contract; Lead snapshot baseline.
- [ ] Task 2 (A/D/B/C parallel): TDD pure modules per contract; B extracts geometry, C adds only opt-in preview path; commits on own branches.
- [ ] Task 3 (E/F parallel with 2): E behavior tests + independent visual measurement; F adapted harness + real baseline B.
- [ ] Task 4 Lead: cherry-pick A,D,B,C; wire BoardCanvas/BoardCard with centralized viewport size, tracker, incremental spatial index, pins, shared lite layer, filtered groups/links/anchors, interaction promotion, focus recovery and cleanup.
- [ ] Task 5: typecheck + production build + affected focused tests. TDD fixes. E independent correctness and screenshots.
- [ ] Task 6: freeze T production SHA/dist; F optimized measurements (not alongside builds/tests), Windows Release desktop, endurance where feasible; report partial honestly.
- [ ] Task 7: review, docs/evidence, check_docs, diff --check, commits, push and remote verification, final report with evidence.

## Review focus
- Hysteresis and unmount boundaries: retained cards still painted/mounted; no blank/duplicate at threshold crossing.
- Dragging/zoom/group move uses realtime displayRect; stale index must not hide moved object; offscreen pins remain mounted.
- Pointerdown promotes lite target without re-click or duplicate selection/drag; double-click remains edit, never zoom.
- Board switch/delete/unmount cancels late fetches/decodes/rAF and closes only unreferenced resources; repeated IDs isolated by boardId.
- Statistics distinguish browser component data from real Tauri Release; PASS only with actual samples and visual/data consistency.
