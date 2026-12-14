# Canvas timing recompute (raw archives)

- Source: docs/performance/closeout-data/canvas
- Warmup rounds excluded; medians are statistics.median over the effective formal rounds.
- wallMs = rounds[].wallMs (whole-round elapsed time); roundTaskMs = rounds[].metrics.round.taskMs (browser task execution time, NOT wall clock); roundScriptMs = rounds[].metrics.round.scriptMs (browser script execution time).
- Missing values are written as null, never as 0.

## Per archive

| target | scenario | samples | wallMs | roundTaskMs | roundScriptMs | interactions | SHA (40) |
|---|---|---:|---:|---:|---:|---|---|
| b | s1000x0 | 5 | 9185 | 8015.031 | 393.418 | OK | a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s250x50 | 5 | 13236 | 11917.407 | 147.918 | OK | a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s500x100 | 5 | 79325 | 78061.382 | 332.043 | OK | a38594138cf043bfa043b7a9300ef6060af8fc84 |
| t | s1000x0 | 5 | 9093 | 7937.849 | 346 | OK | ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s250x50 | 5 | 4165 | 2584.188 | 139.046 | OK | ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s500x100 | 5 | 10110 | 8202.689 | 333.941 | OK | ced392506844faa039c879c328e9ff3cd1c23076 |

## Paired comparison (reduction = (B-T)/B from unrounded medians)

| scenario | metric | unit | B | T | delta (T-B) | reduction |
|---|---|---|---:|---:|---:|---:|
| s1000x0 | wallMs | ms | 9185 | 9093 | -92 | 1.00% |
| s1000x0 | roundTaskMs | ms | 8015.031 | 7937.849 | -77.182 | 0.96% |
| s1000x0 | roundScriptMs | ms | 393.418 | 346 | -47.418 | 12.05% |
| s250x50 | wallMs | ms | 13236 | 4165 | -9071 | 68.53% |
| s250x50 | roundTaskMs | ms | 11917.407 | 2584.188 | -9333.219 | 78.32% |
| s250x50 | roundScriptMs | ms | 147.918 | 139.046 | -8.872 | 6.00% |
| s500x100 | wallMs | ms | 79325 | 10110 | -69215 | 87.25% |
| s500x100 | roundTaskMs | ms | 78061.382 | 8202.689 | -69858.693 | 89.49% |
| s500x100 | roundScriptMs | ms | 332.043 | 333.941 | 1.898 | -0.57% |

## Interaction records

| target | scenario | result | notes |
|---|---|---|---|
| b | s1000x0 | OK | rounds 0,1,2,3,4: documented multi-select collapse (semantics=free-move, directionMatchesRequested=false, membersReflowed=false); recorded as product behavior, not counted as a measurement failure |
| b | s250x50 | OK | rounds 0,1,2,3,4: documented multi-select collapse (semantics=group-reorder, directionMatchesRequested=false, membersReflowed=true); recorded as product behavior, not counted as a measurement failure |
| b | s500x100 | OK | rounds 0,1,2,3,4: documented multi-select collapse (semantics=group-reorder, directionMatchesRequested=false, membersReflowed=true); recorded as product behavior, not counted as a measurement failure |
| t | s1000x0 | OK | rounds 0,1,2,3,4: documented multi-select collapse (semantics=free-move, directionMatchesRequested=false, membersReflowed=false); recorded as product behavior, not counted as a measurement failure |
| t | s250x50 | OK | rounds 0,1,2,3,4: documented multi-select collapse (semantics=group-reorder, directionMatchesRequested=false, membersReflowed=true); recorded as product behavior, not counted as a measurement failure |
| t | s500x100 | OK | rounds 0,1,2,3,4: documented multi-select collapse (semantics=group-reorder, directionMatchesRequested=false, membersReflowed=true); recorded as product behavior, not counted as a measurement failure |

## Interaction field detail (first formal round)

The same assertions are checked on every formal round; these are the recorded fields of the first one, so a clamped drag or a peak zoom is not hidden by a rounded summary.

| target | scenario | dragCard moved/expected/dom | dragGroup moved/expected/dom; membersFollow | zoom start -> peak -> after (samples) | boxSelect selected/expectedInRect/steps/dom; multi semantics/dir/reflow |
|---|---|---|---|---|---|
| b | s1000x0 | -140,-80 / -140,-80 / -140,-80 | skipped (0 groups in this scenario (dragGroup is the only phase a zero-group scenario skips)) | 1 -> 1.71601 -> 1 (18) | 1/29/29/1; free-move/false/false |
| b | s250x50 | -140,-80 / -140,-80 / -140,-80 | 72,-60 / 140,-60 / 72,-60; true | 1 -> 1.71601 -> 1 (15) | 1/14/14/1; group-reorder/false/true |
| b | s500x100 | -140,-80 / -140,-80 / -140,-80 | 72,-60 / 140,-60 / 72,-60; true | 1 -> 1.71601 -> 1 (17) | 1/14/14/1; group-reorder/false/true |
| t | s1000x0 | -140,-80 / -140,-80 / -140,-80 | skipped (0 groups in this scenario (dragGroup is the only phase a zero-group scenario skips)) | 1 -> 1.71601 -> 1 (16) | 1/29/29/1; free-move/false/false |
| t | s250x50 | -140,-80 / -140,-80 / -140,-80 | 72,-60 / 140,-60 / 72,-60; true | 1 -> 1.71601 -> 1 (22) | 1/14/14/1; group-reorder/false/true |
| t | s500x100 | -140,-80 / -140,-80 / -140,-80 | 72,-60 / 140,-60 / 72,-60; true | 1 -> 1.71601 -> 1 (14) | 1/14/14/1; group-reorder/false/true |

## Checks

| target | scenario | check | result | detail |
|---|---|---|---|---|
| b | s1000x0 | sha-40-hex | PASS | sha=a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s1000x0 | sha-matches-env | PASS | archive=a38594138cf043bfa043b7a9300ef6060af8fc84 env=a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s1000x0 | target-name-matches-dir | PASS | archive=b dir=b |
| b | s1000x0 | scenario-matches-file | PASS | archive=s1000x0 file=s1000x0 |
| b | s1000x0 | scenario-matches-rounds | PASS | 0 mismatch(es) |
| b | s1000x0 | effective-rounds | PASS | formal=5 expected=5 |
| b | s1000x0 | wall-and-task-present | PASS | wall=5/5 task=5/5 |
| b | s1000x0 | script-present | PASS | script=5/5 |
| b | s1000x0 | interactions | PASS | 0 failed round check(s) |
| b | s250x50 | sha-40-hex | PASS | sha=a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s250x50 | sha-matches-env | PASS | archive=a38594138cf043bfa043b7a9300ef6060af8fc84 env=a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s250x50 | target-name-matches-dir | PASS | archive=b dir=b |
| b | s250x50 | scenario-matches-file | PASS | archive=s250x50 file=s250x50 |
| b | s250x50 | scenario-matches-rounds | PASS | 0 mismatch(es) |
| b | s250x50 | effective-rounds | PASS | formal=5 expected=5 |
| b | s250x50 | wall-and-task-present | PASS | wall=5/5 task=5/5 |
| b | s250x50 | script-present | PASS | script=5/5 |
| b | s250x50 | interactions | PASS | 0 failed round check(s) |
| b | s500x100 | sha-40-hex | PASS | sha=a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s500x100 | sha-matches-env | PASS | archive=a38594138cf043bfa043b7a9300ef6060af8fc84 env=a38594138cf043bfa043b7a9300ef6060af8fc84 |
| b | s500x100 | target-name-matches-dir | PASS | archive=b dir=b |
| b | s500x100 | scenario-matches-file | PASS | archive=s500x100 file=s500x100 |
| b | s500x100 | scenario-matches-rounds | PASS | 0 mismatch(es) |
| b | s500x100 | effective-rounds | PASS | formal=5 expected=5 |
| b | s500x100 | wall-and-task-present | PASS | wall=5/5 task=5/5 |
| b | s500x100 | script-present | PASS | script=5/5 |
| b | s500x100 | interactions | PASS | 0 failed round check(s) |
| t | s1000x0 | sha-40-hex | PASS | sha=ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s1000x0 | sha-matches-env | PASS | archive=ced392506844faa039c879c328e9ff3cd1c23076 env=ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s1000x0 | target-name-matches-dir | PASS | archive=t dir=t |
| t | s1000x0 | scenario-matches-file | PASS | archive=s1000x0 file=s1000x0 |
| t | s1000x0 | scenario-matches-rounds | PASS | 0 mismatch(es) |
| t | s1000x0 | effective-rounds | PASS | formal=5 expected=5 |
| t | s1000x0 | wall-and-task-present | PASS | wall=5/5 task=5/5 |
| t | s1000x0 | script-present | PASS | script=5/5 |
| t | s1000x0 | interactions | PASS | 0 failed round check(s) |
| t | s250x50 | sha-40-hex | PASS | sha=ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s250x50 | sha-matches-env | PASS | archive=ced392506844faa039c879c328e9ff3cd1c23076 env=ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s250x50 | target-name-matches-dir | PASS | archive=t dir=t |
| t | s250x50 | scenario-matches-file | PASS | archive=s250x50 file=s250x50 |
| t | s250x50 | scenario-matches-rounds | PASS | 0 mismatch(es) |
| t | s250x50 | effective-rounds | PASS | formal=5 expected=5 |
| t | s250x50 | wall-and-task-present | PASS | wall=5/5 task=5/5 |
| t | s250x50 | script-present | PASS | script=5/5 |
| t | s250x50 | interactions | PASS | 0 failed round check(s) |
| t | s500x100 | sha-40-hex | PASS | sha=ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s500x100 | sha-matches-env | PASS | archive=ced392506844faa039c879c328e9ff3cd1c23076 env=ced392506844faa039c879c328e9ff3cd1c23076 |
| t | s500x100 | target-name-matches-dir | PASS | archive=t dir=t |
| t | s500x100 | scenario-matches-file | PASS | archive=s500x100 file=s500x100 |
| t | s500x100 | scenario-matches-rounds | PASS | 0 mismatch(es) |
| t | s500x100 | effective-rounds | PASS | formal=5 expected=5 |
| t | s500x100 | wall-and-task-present | PASS | wall=5/5 task=5/5 |
| t | s500x100 | script-present | PASS | script=5/5 |
| t | s500x100 | interactions | PASS | 0 failed round check(s) |

## Cross-check against canvas-check.py

- File: docs/performance/closeout-data/canvas/canvas-check.txt
- Printed lines: 6; matched: 6 / 6
- Mismatches: none
