# QIO 0.3.8 Phase-1 B/T comparison (generated 2026-12-14T13:37:58.172Z)

Targets: before=b after=t

Missing inputs: questions/b, questions/t

## Canvas (median over measured rounds; reduction = (B-T)/B from unrounded medians)

wallMs = rounds[].wallMs (whole-round elapsed time). roundTaskMs = rounds[].metrics.round.taskMs (browser task execution time, NOT wall clock). roundScriptMs = rounds[].metrics.round.scriptMs (browser script execution time).

### s1000x0  B(b)=a38594138cf043bfa043b7a9300ef6060af8fc84  T(t)=ced392506844faa039c879c328e9ff3cd1c23076  rounds=5/5  steps=0.1/0.1

| metric | unit | B | T | delta (T-B) | reduction |
|---|---|---:|---:|---:|---:|
| wallMs | ms | 9185 | 9093 | -92 | 1.00% |
| roundTaskMs | ms | 8015.031 | 7937.849 | -77.182 | 0.96% |
| roundScriptMs | ms | 393.418 | 346 | -47.418 | 12.05% |
| mountStableMs | ms | 864.8 | 813.9 | -50.9 | 5.89% |
| mountRenderSyncMs | ms | 640.1 | 605 | -35.1 | 5.48% |
| mountScriptMs | ms | 13.68 | 14.13 | 0.45 | -3.31% |
| mountLayoutMs | ms | 41.96 | 40.54 | -1.42 | 3.39% |
| dragCardScriptMs | ms | 175.48 | 149.69 | -25.8 | 14.70% |
| dragGroupScriptMs | ms | 0.27 | 0.26 | 0 | 1.49% |
| zoomScriptMs | ms | 3.35 | 3.77 | 0.42 | -12.50% |
| boxSelectScriptMs | ms | 197.1 | 178.66 | -18.43 | 9.35% |
| dragCardP95 | ms | 633.5 | 583.3 | -50.2 | 7.92% |
| dragGroupP95 | ms | null | null | null | null |
| zoomP95 | ms | 175.1 | 183.4 | 8.3 | -4.74% |
| boxSelectP95 | ms | 527.3 | 525.1 | -2.2 | 0.42% |
| allP95 | ms | 408.3 | 400 | -8.3 | 2.03% |
| allMaxFrameMs | ms | 833.4 | 783.3 | -50.1 | 6.01% |
| dragCardSlow33 | ratio | 0.6 | 0.67 | 0.07 | -11.11% |
| dragGroupSlow33 | ratio | null | null | null | null |
| zoomSlow33 | ratio | 0.4 | 0.4 | 0 | 0.00% |
| boxSelectSlow33 | ratio | 0.52 | 0.52 | 0 | 0.33% |
| allSlow33 | ratio | 0.16 | 0.16 | 0 | -0.68% |
| longTaskTotalMs | ms | 7566 | 7488 | -78 | 1.03% |
| heapUsedMB | MB | 270.24 | 252.94 | -17.3 | 6.40% |
| heapTotalMB | MB | 460.6 | 385.15 | -75.45 | 16.38% |
| nodes | count | 97211 | 97211 | 0 | 0.00% |
| consoleErrors | count | 0 | 0 | 0 | null |

### s250x50  B(b)=a38594138cf043bfa043b7a9300ef6060af8fc84  T(t)=ced392506844faa039c879c328e9ff3cd1c23076  rounds=5/5  steps=0.1/0.1

| metric | unit | B | T | delta (T-B) | reduction |
|---|---|---:|---:|---:|---:|
| wallMs | ms | 13236 | 4165 | -9071 | 68.53% |
| roundTaskMs | ms | 11917.407 | 2584.188 | -9333.219 | 78.32% |
| roundScriptMs | ms | 147.918 | 139.046 | -8.872 | 6.00% |
| mountStableMs | ms | 615.6 | 264.5 | -351.1 | 57.03% |
| mountRenderSyncMs | ms | 365.4 | 188 | -177.4 | 48.55% |
| mountScriptMs | ms | 4.5 | 4.29 | -0.21 | 4.58% |
| mountLayoutMs | ms | 13.89 | 14.02 | 0.14 | -0.98% |
| dragCardScriptMs | ms | 57.08 | 51.3 | -5.78 | 10.12% |
| dragGroupScriptMs | ms | 34.06 | 28.79 | -5.28 | 15.49% |
| zoomScriptMs | ms | 3.32 | 7.27 | 3.95 | -119.09% |
| boxSelectScriptMs | ms | 49.7 | 40.15 | -9.54 | 19.20% |
| dragCardP95 | ms | 566.8 | 166.7 | -400.1 | 70.59% |
| dragGroupP95 | ms | 275 | 66.6 | -208.4 | 75.78% |
| zoomP95 | ms | 441.7 | 50.1 | -391.6 | 88.66% |
| boxSelectP95 | ms | 516.7 | 133.4 | -383.3 | 74.18% |
| allP95 | ms | 466.6 | 83.3 | -383.3 | 82.15% |
| allMaxFrameMs | ms | 633.4 | 241.6 | -391.8 | 61.86% |
| dragCardSlow33 | ratio | 0.46 | 0.29 | -0.17 | 36.27% |
| dragGroupSlow33 | ratio | 0.25 | 0.21 | -0.04 | 16.67% |
| zoomSlow33 | ratio | 0.46 | 0.32 | -0.15 | 31.58% |
| boxSelectSlow33 | ratio | 0.43 | 0.14 | -0.3 | 67.91% |
| allSlow33 | ratio | 0.16 | 0.11 | -0.05 | 33.01% |
| longTaskTotalMs | ms | 11601 | 2033 | -9568 | 82.48% |
| heapUsedMB | MB | 73.65 | 199.84 | 126.2 | -171.36% |
| heapTotalMB | MB | 166.38 | 338 | 171.63 | -103.15% |
| nodes | count | 17955 | 106195 | 88240 | -491.45% |
| consoleErrors | count | 0 | 0 | 0 | null |

### s500x100  B(b)=a38594138cf043bfa043b7a9300ef6060af8fc84  T(t)=ced392506844faa039c879c328e9ff3cd1c23076  rounds=5/5  steps=0.1/0.1

| metric | unit | B | T | delta (T-B) | reduction |
|---|---|---:|---:|---:|---:|
| wallMs | ms | 79325 | 10110 | -69215 | 87.25% |
| roundTaskMs | ms | 78061.382 | 8202.689 | -69858.693 | 89.49% |
| roundScriptMs | ms | 332.043 | 333.941 | 1.898 | -0.57% |
| mountStableMs | ms | 3273.1 | 620.3 | -2652.8 | 81.05% |
| mountRenderSyncMs | ms | 1806 | 441.5 | -1364.5 | 75.55% |
| mountScriptMs | ms | 7.99 | 8.16 | 0.17 | -2.11% |
| mountLayoutMs | ms | 29.56 | 28.59 | -0.98 | 3.31% |
| dragCardScriptMs | ms | 128.8 | 133.86 | 5.06 | -3.93% |
| dragGroupScriptMs | ms | 85.38 | 68.57 | -16.81 | 19.69% |
| zoomScriptMs | ms | 3.51 | 6.45 | 2.94 | -83.71% |
| boxSelectScriptMs | ms | 103.5 | 117 | 13.5 | -13.05% |
| dragCardP95 | ms | 3624.9 | 461 | -3163.9 | 87.28% |
| dragGroupP95 | ms | 1691.7 | 283.2 | -1408.5 | 83.26% |
| zoomP95 | ms | 4475 | 138 | -4337 | 96.92% |
| boxSelectP95 | ms | 3325.1 | 443.6 | -2881.5 | 86.66% |
| allP95 | ms | 3266.7 | 351.3 | -2915.4 | 89.25% |
| allMaxFrameMs | ms | 4475 | 620.7 | -3854.3 | 86.13% |
| dragCardSlow33 | ratio | 0.55 | 0.6 | 0.05 | -10.00% |
| dragGroupSlow33 | ratio | 0.27 | 0.26 | -0.01 | 4.35% |
| zoomSlow33 | ratio | 0.38 | 0.4 | 0.03 | -6.67% |
| boxSelectSlow33 | ratio | 0.4 | 0.44 | 0.04 | -10.00% |
| allSlow33 | ratio | 0.16 | 0.19 | 0.03 | -20.23% |
| longTaskTotalMs | ms | 77613 | 7193 | -70420 | 90.73% |
| heapUsedMB | MB | 38.68 | 158.99 | 120.31 | -311.05% |
| heapTotalMB | MB | 190.92 | 305.25 | 114.33 | -59.88% |
| nodes | count | 35374 | 70711 | 35337 | -99.90% |
| consoleErrors | count | 0 | 0 | 0 | null |

### s1000x200  B(b)=a38594138cf043bfa043b7a9300ef6060af8fc84  T(t)=ced392506844faa039c879c328e9ff3cd1c23076  rounds=5/5  steps=0.1/0.1

| metric | unit | B | T | delta (T-B) | reduction |
|---|---|---:|---:|---:|---:|
| wallMs | ms | 663282 | 17127 | -646155 | 97.42% |
| roundTaskMs | ms | 662191.493 | 15941.793 | -646249.7 | 97.59% |
| roundScriptMs | ms | 656.275 | 588.389 | -67.886 | 10.34% |
| mountStableMs | ms | 25094.4 | 1154.7 | -23939.7 | 95.40% |
| mountRenderSyncMs | ms | 12897.7 | 932.6 | -11965.1 | 92.77% |
| mountScriptMs | ms | 15.06 | 14.17 | -0.89 | 5.92% |
| mountLayoutMs | ms | 57.01 | 56.37 | -0.65 | 1.13% |
| dragCardScriptMs | ms | 260.78 | 263.08 | 2.3 | -0.88% |
| dragGroupScriptMs | ms | 182.62 | 120.94 | -61.68 | 33.78% |
| zoomScriptMs | ms | 5.37 | 3.59 | -1.78 | 33.14% |
| boxSelectScriptMs | ms | 194.12 | 175.38 | -18.74 | 9.66% |
| dragCardP95 | ms | 27450 | 1050 | -26400 | 96.17% |
| dragGroupP95 | ms | 14005.8 | 816.7 | -13189.1 | 94.17% |
| zoomP95 | ms | 26524.5 | 191.8 | -26332.7 | 99.28% |
| boxSelectP95 | ms | 28184.7 | 883.4 | -27301.3 | 96.87% |
| allP95 | ms | 26676.3 | 708.3 | -25968 | 97.34% |
| allMaxFrameMs | ms | 28541.6 | 1149.9 | -27391.7 | 95.97% |
| dragCardSlow33 | ratio | 0.75 | 0.86 | 0.11 | -14.29% |
| dragGroupSlow33 | ratio | 0.46 | 0.32 | -0.15 | 31.58% |
| zoomSlow33 | ratio | 0.35 | 0.38 | 0.02 | -6.25% |
| boxSelectSlow33 | ratio | 0.55 | 0.48 | -0.07 | 12.00% |
| allSlow33 | ratio | 0.23 | 0.17 | -0.06 | 25.18% |
| longTaskTotalMs | ms | 661353 | 15228 | -646125 | 97.70% |
| heapUsedMB | MB | 124.23 | 443.46 | 319.22 | -256.96% |
| heapTotalMB | MB | 193.33 | 503.19 | 309.86 | -160.28% |
| nodes | count | 65683 | 131325 | 65642 | -99.94% |
| consoleErrors | count | 0 | 0 | 0 | null |

## Template counts (per parent render; separately sampled)

| target | scenario | cards | per-card binding present | per-card filter calls / render | per-card member lookups / render | residual computed calls (selection step) | residual computed callbacks | mount filter calls | mount callbacks |
|---|---|---|---|---:|---:|---:|---:|---:|---:|

## Questions (pending GET delta / max concurrency / event-to-stable)

| scenario | B GET | T GET | B maxConc | T maxConc | B stable ms | T stable ms | B group | T group | B visible | T visible | final state equal |
|---|---:|---:|---:|---:|---:|---:|---|---|---|---|---|

## Backend (same probe, same environment; reduction = (B-T)/B)

| size | path | B SQL | T SQL | SQL reduction | B median ms | T median ms | ms reduction | digest same |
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
