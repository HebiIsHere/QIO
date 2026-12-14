# QIO 0.3.8 Phase-1 B/C comparison (generated 2026-12-14T08:56:20.955Z)

Missing inputs: questions/b, questions/c

## Canvas (median over measured rounds; reduction = (B-C)/B)

### s1000x0  B=a3859413 C=ced39250  rounds=5/5  steps=0.1/0.1

| metric | unit | B | C | delta (C-B) | reduction |
|---|---|---:|---:|---:|---:|
| mountStableMs | ms | 864.8 | 813.9 | -50.9 | 5.89% |
| mountRenderSyncMs | ms | 640.1 | 605 | -35.1 | 5.48% |
| mountScriptMs | ms | 13.68 | 14.13 | 0.45 | -3.29% |
| mountLayoutMs | ms | 41.96 | 40.54 | -1.42 | 3.38% |
| dragCardScriptMs | ms | 175.48 | 149.69 | -25.79 | 14.7% |
| dragGroupScriptMs | ms | 0.27 | 0.26 | -0.01 | 3.7% |
| zoomScriptMs | ms | 3.35 | 3.77 | 0.42 | -12.54% |
| boxSelectScriptMs | ms | 197.1 | 178.66 | -18.44 | 9.36% |
| roundScriptMs | ms | 393.42 | 346 | -47.42 | 12.05% |
| dragCardP95 | ms | 633.5 | 583.3 | -50.2 | 7.92% |
| dragGroupP95 | ms | n/a | n/a | n/a | n/a |
| zoomP95 | ms | 175.1 | 183.4 | 8.3 | -4.74% |
| boxSelectP95 | ms | 527.3 | 525.1 | -2.2 | 0.42% |
| allP95 | ms | 408.3 | 400 | -8.3 | 2.03% |
| allMaxFrameMs | ms | 833.4 | 783.3 | -50.1 | 6.01% |
| dragCardSlow33 | ratio | 0.6 | 0.67 | 0.07 | -11.67% |
| dragGroupSlow33 | ratio | n/a | n/a | n/a | n/a |
| zoomSlow33 | ratio | 0.4 | 0.4 | 0 | 0% |
| boxSelectSlow33 | ratio | 0.52 | 0.52 | 0 | 0% |
| allSlow33 | ratio | 0.16 | 0.16 | 0 | 0% |
| longTaskTotalMs | ms | 7566 | 7488 | -78 | 1.03% |
| heapUsedMB | MB | 270.24 | 252.94 | -17.3 | 6.4% |
| heapTotalMB | MB | 460.6 | 385.15 | -75.45 | 16.38% |
| nodes | count | 97211 | 97211 | 0 | 0% |
| consoleErrors | count | 0 | 0 | 0 | n/a |

### s250x50  B=a3859413 C=ced39250  rounds=5/5  steps=0.1/0.1

| metric | unit | B | C | delta (C-B) | reduction |
|---|---|---:|---:|---:|---:|
| mountStableMs | ms | 615.6 | 264.5 | -351.1 | 57.03% |
| mountRenderSyncMs | ms | 365.4 | 188 | -177.4 | 48.55% |
| mountScriptMs | ms | 4.5 | 4.29 | -0.21 | 4.67% |
| mountLayoutMs | ms | 13.89 | 14.02 | 0.13 | -0.94% |
| dragCardScriptMs | ms | 57.08 | 51.3 | -5.78 | 10.13% |
| dragGroupScriptMs | ms | 34.06 | 28.79 | -5.27 | 15.47% |
| zoomScriptMs | ms | 3.32 | 7.27 | 3.95 | -118.98% |
| boxSelectScriptMs | ms | 49.7 | 40.15 | -9.55 | 19.22% |
| roundScriptMs | ms | 147.92 | 139.05 | -8.87 | 6% |
| dragCardP95 | ms | 566.8 | 166.7 | -400.1 | 70.59% |
| dragGroupP95 | ms | 275 | 66.6 | -208.4 | 75.78% |
| zoomP95 | ms | 441.7 | 50.1 | -391.6 | 88.66% |
| boxSelectP95 | ms | 516.7 | 133.4 | -383.3 | 74.18% |
| allP95 | ms | 466.6 | 83.3 | -383.3 | 82.15% |
| allMaxFrameMs | ms | 633.4 | 241.6 | -391.8 | 61.86% |
| dragCardSlow33 | ratio | 0.46 | 0.29 | -0.17 | 36.96% |
| dragGroupSlow33 | ratio | 0.25 | 0.21 | -0.04 | 16% |
| zoomSlow33 | ratio | 0.46 | 0.32 | -0.14 | 30.43% |
| boxSelectSlow33 | ratio | 0.43 | 0.14 | -0.29 | 67.44% |
| allSlow33 | ratio | 0.16 | 0.11 | -0.05 | 31.25% |
| longTaskTotalMs | ms | 11601 | 2033 | -9568 | 82.48% |
| heapUsedMB | MB | 73.65 | 199.84 | 126.19 | -171.34% |
| heapTotalMB | MB | 166.38 | 338 | 171.62 | -103.15% |
| nodes | count | 17955 | 106195 | 88240 | -491.45% |
| consoleErrors | count | 0 | 0 | 0 | n/a |

### s500x100  B=a3859413 C=ced39250  rounds=5/5  steps=0.1/0.1

| metric | unit | B | C | delta (C-B) | reduction |
|---|---|---:|---:|---:|---:|
| mountStableMs | ms | 3273.1 | 620.3 | -2652.8 | 81.05% |
| mountRenderSyncMs | ms | 1806 | 441.5 | -1364.5 | 75.55% |
| mountScriptMs | ms | 7.99 | 8.16 | 0.17 | -2.13% |
| mountLayoutMs | ms | 29.56 | 28.59 | -0.97 | 3.28% |
| dragCardScriptMs | ms | 128.8 | 133.86 | 5.06 | -3.93% |
| dragGroupScriptMs | ms | 85.38 | 68.57 | -16.81 | 19.69% |
| zoomScriptMs | ms | 3.51 | 6.45 | 2.94 | -83.76% |
| boxSelectScriptMs | ms | 103.5 | 117 | 13.5 | -13.04% |
| roundScriptMs | ms | 332.04 | 333.94 | 1.9 | -0.57% |
| dragCardP95 | ms | 3624.9 | 461 | -3163.9 | 87.28% |
| dragGroupP95 | ms | 1691.7 | 283.2 | -1408.5 | 83.26% |
| zoomP95 | ms | 4475 | 138 | -4337 | 96.92% |
| boxSelectP95 | ms | 3325.1 | 443.6 | -2881.5 | 86.66% |
| allP95 | ms | 3266.7 | 351.3 | -2915.4 | 89.25% |
| allMaxFrameMs | ms | 4475 | 620.7 | -3854.3 | 86.13% |
| dragCardSlow33 | ratio | 0.55 | 0.6 | 0.05 | -9.09% |
| dragGroupSlow33 | ratio | 0.27 | 0.26 | -0.01 | 3.7% |
| zoomSlow33 | ratio | 0.38 | 0.4 | 0.02 | -5.26% |
| boxSelectSlow33 | ratio | 0.4 | 0.44 | 0.04 | -10% |
| allSlow33 | ratio | 0.16 | 0.19 | 0.03 | -18.75% |
| longTaskTotalMs | ms | 77613 | 7193 | -70420 | 90.73% |
| heapUsedMB | MB | 38.68 | 158.99 | 120.31 | -311.04% |
| heapTotalMB | MB | 190.92 | 305.25 | 114.33 | -59.88% |
| nodes | count | 35374 | 70711 | 35337 | -99.9% |
| consoleErrors | count | 0 | 0 | 0 | n/a |

## Template counts (per parent render; separately sampled)

| target | scenario | cards | per-card binding present | per-card filter calls / render | per-card member lookups / render | residual computed calls (selection step) | residual computed callbacks | mount filter calls | mount callbacks |
|---|---|---|---|---:|---:|---:|---:|---:|---:|

## Questions (pending GET delta / max concurrency / event-to-stable)

| scenario | B GET | C GET | B maxConc | C maxConc | B stable ms | C stable ms | B group | C group | B visible | C visible | final state equal |
|---|---:|---:|---:|---:|---:|---:|---|---|---|---|---|

## Backend (same probe, same environment; reduction = (B-C)/B)

| size | path | B SQL | C SQL | SQL reduction | B median ms | C median ms | ms reduction | digest same |
|---|---|---:|---:|---:|---:|---:|---:|---|
| 10 | fingerprints | 81 | 3 | 96.3% | 0.619 | 0.307 | 50.4% | true |
| 10 | prediction_rules | 81 | 3 | 96.3% | 0.646 | 0.301 | 53.41% | true |
| 10 | default | 93 | 2 | 97.85% | 0.894 | 0.209 | 76.62% | true |
| 100 | fingerprints | 801 | 3 | 99.63% | 12.19 | 2.845 | 76.66% | true |
| 100 | prediction_rules | 801 | 3 | 99.63% | 12.191 | 2.847 | 76.65% | true |
| 100 | default | 903 | 2 | 99.78% | 15.395 | 0.82 | 94.67% | true |
| 500 | fingerprints | 4001 | 3 | 99.93% | 300.262 | 15.31 | 94.9% | true |
| 500 | prediction_rules | 4001 | 3 | 99.93% | 295.737 | 16.261 | 94.5% | true |
| 500 | default | 4503 | 2 | 99.96% | 310.356 | 4.397 | 98.58% | true |
| 1000 | fingerprints | 8001 | 3 | 99.96% | 1049.109 | 42.526 | 95.95% | true |
| 1000 | prediction_rules | 8001 | 3 | 99.96% | 1092.835 | 45.812 | 95.81% | true |
| 1000 | default | 9003 | 2 | 99.98% | 1143.688 | 9.531 | 99.17% | true |
| edges | fingerprints | 75 | 3 | 96% | 1.247 | 0.493 | 60.47% | true |
| edges | prediction_rules | 75 | 3 | 96% | 1.14 | 0.481 | 57.81% | true |
| edges | recent_1 | 43 | 3 | 93.02% | 0.668 | 0.274 | 58.98% | true |
| edges | recent_3 | 59 | 3 | 94.92% | 0.846 | 0.392 | 53.66% | true |
| edges | recent_7 | 84 | 3 | 96.43% | 1.117 | 0.395 | 64.64% | true |
| edges | default | 89 | 2 | 97.75% | 1.653 | 0.466 | 71.81% | true |
| edges | weighted | 89 | 5 | 94.38% | 1.681 | 0.885 | 47.35% | true |
| edges | rewrite | 192 | 5 | 97.4% | 3.465 | 1.069 | 69.15% | true |
| edges | expand | 176 | 5 | 97.16% | 3.683 | 1.369 | 62.83% | true |
| edges | explicit | 89 | 2 | 97.75% | 2.143 | 0.992 | 53.71% | true |
| edges | both | 192 | 5 | 97.4% | 4.306 | 2.067 | 52% | true |
| edges | after_edit | 75 | 3 | 96% | 1.046 | 0.778 | 25.62% | true |
