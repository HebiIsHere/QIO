# R4 evidence excerpts (Agent D) — verbatim excerpts from local logs

Full logs stay local at `D:\qio-dev\_logs\p3b-closeout-d\` (not committed; large). Excerpts below are verbatim lines from those logs. Worktree: `D:\qio-dev\worktrees\p3b-closeout-d`; branch `perf/qio-038-phase3b-closeout-d`.

## A. S baseline 50278e5b (before fixes)

### A1. `phase3b-a-renderPlan.test.ts` — local `S-renderPlan.log`
Command: `.\node_modules\.bin\vitest.cmd run src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts --maxWorkers=2 --reporter=verbose` (frontend; NODE_OPTIONS cleared, no heap override)
```
→ BoardRenderPlan sets are read-only
→ BoardRenderPlan sets are read-only
FAIL  src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts > renderPlan · frozen constants and fresh plans >
TypeError: BoardRenderPlan sets are read-only
FAIL  src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts > BoardRenderPlanTracker · board isolation, copyin
TypeError: BoardRenderPlan sets are read-only
Test Files  1 failed (1)
Tests  2 failed | 17 passed (19)
```

### A2. `phase3b-e-composables.test.ts` — local `S-composables.log`
Command: `.\node_modules\.bin\vitest.cmd run src/composables/__tests__/phase3b-e-composables.test.ts --maxWorkers=2 --reporter=verbose`
```
FATAL ERROR: Ineffective mark-compacts near heap limit Allocation failed - JavaScript heap out of memory
Caused by: Error: Worker exited unexpectedly
Test Files   (1)
Tests   (6)
Start at  08:55:59
Duration  29.41s (transform 137ms, setup 38ms, import 229ms, tests 0ms, environment 1.45s)
```

### A3. Per-case filtered runs of the original S `phase3b-e-composables.test.ts`
临时把 `git show 50278e5b:frontend/src/composables/__tests__/phase3b-e-composables.test.ts` 写到 `zz-tmp-orig-s-composables.test.ts`，用 `--maxWorkers=1 -t <filter>` 逐用例跑（结束后删除临时文件，未提交）：
- `依赖变化同步反映`（`S-orig-r4-2-groups.log`）:
```
→ expected true to be false // Object.is equality
AssertionError: expected true to be false // Object.is equality
❯ src/composables/__tests__/zz-tmp-orig-s-composables.test.ts:37:54
Test Files  1 failed (1)
Tests  1 failed | 5 skipped (6)
```
- `scope 自动清理`（`S-orig-r4-3-scope.log`）:
```
→ expected { visibleCardIds: Set{}, …(6) } to be { …(7) } // Object.is equality
AssertionError: expected { visibleCardIds: Set{}, …(6) } to be { …(7) } // Object.is equality
❯ src/composables/__tests__/zz-tmp-orig-s-composables.test.ts:78:28
Test Files  1 failed (1)
Tests  1 failed | 5 skipped (6)
```
- `初次挂载量一次`（`S-orig-r4-4-resize.log`）:
```
→ expected [ { clientWidth: 800, …(2) } ] to include { clientWidth: 800, …(2) }
AssertionError: expected [ { clientWidth: 800, …(2) } ] to include { clientWidth: 800, …(2) }
❯ src/composables/__tests__/zz-tmp-orig-s-composables.test.ts:143:25
Test Files  1 failed (1)
Tests  1 failed | 5 skipped (6)
```
- `visibilitychange 仅 visible`（`S-orig-r4-5-dpr.log`）:
```
FATAL ERROR: Ineffective mark-compacts near heap limit Allocation failed - JavaScript heap out of memory
Test Files   (1)
Tests  5 skipped (6)
```
- `refresh 同步重测` 单独跑 PASS（不触及 dispose 保持/RO/DPR 断言）:
```
Test Files  1 passed (1)
Tests  1 passed | 5 skipped (6)
```

## B. Repaired targeted run (after cfca5ed5) — `D-R4-final.log`
Command: `.\node_modules\.bin\vitest.cmd run src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts src/interactive/render/__tests__/phase3b-e-culling-plan.test.ts src/composables/__tests__/phase3b-e-composables.test.ts src/composables/__tests__/phase3b-a-useBoardRenderPlan.test.ts src/composables/__tests__/phase3b-d2-boardViewportSize.test.ts --maxWorkers=2 --reporter=verbose`
```
✓ src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts (19 tests)
✓ src/composables/__tests__/phase3b-a-useBoardRenderPlan.test.ts (11 tests)
✓ src/composables/__tests__/phase3b-d2-boardViewportSize.test.ts (9 tests)
✓ src/composables/__tests__/phase3b-e-composables.test.ts (8 tests)
✓ src/interactive/render/__tests__/phase3b-e-culling-plan.test.ts (20 tests)
Test Files  5 passed (5)
Tests  67 passed (67)
Duration  4.15s (transform 245ms, setup 64ms, import 468ms, tests 107ms, environment 4.91s)
```

### B2. `phase3b-e-composables.test.ts` alone x3 (no OOM, deterministic) — `D-e-composables-run{1,2,3}.log`
```
run1: Test Files 1 passed (1); Tests 8 passed (8); Duration 1.26s
run2: Test Files 1 passed (1); Tests 8 passed (8); Duration 1.41s
run3: Test Files 1 passed (1); Tests 8 passed (8); Duration 1.27s
```

## C. Other phase3b files at S (unchanged; S baseline all PASS; logs local S-*.log)
- `phase3b-e-culling-plan`: 20 passed
- `phase3b-e-links-pins-wheel`: 12 passed
- `phase3b-e-lod-painter`: 16 passed
- `phase3b-e-attachments`: 12 passed
- `phase3b-b2-painter`: 11 passed
- `phase3b-b2-layer`: 7 passed
- `phase3b-a-useBoardRenderPlan`: 11 passed
- `phase3b-d2-boardViewportSize`: 9 passed

## D. Commit provenance
- S baseline: `50278e5b69d0ca56e035ae296d02fbb998797732`
- R4 tests commit: `cfca5ed59f4f06b5d4c66a3f3362152f9a807df9` (message includes `[skip ci]`)
- R6 tooling commit: `feaa1716ce401ce7e845d7c2a99bcd971d61594d` (message includes `[skip ci]`)
- R6 README commit (Lead): `76dd19497366781db67d5a7f5b313a2237897c97`
