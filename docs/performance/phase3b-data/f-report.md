# QIO Phase 3B — Agent F independent performance report (final, with honest gaps)

Branch: `perf/qio-038-phase3b-f` (own worktree only; no production functionality edited).

## Provenance and separation
- Baseline source: `940f95fd2779a7eab06fac6c712c61b68ed4c18a`; own worktree HEAD `042b0893` differs from baseline only by docs (contract + plan).
- Fresh B production dist supplied by Lead: `D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-B` (429 files, 20,027,490 bytes; index.html SHA-256 matches my independent baseline Vite build from own worktree). Lead manifest aggregate SHA-256: `6b66b7d86d9c5ebd23530a5ae5102cf9abc1128db08d238bcbf3d1a5e11885c6` (their manifest formula); my independent path+NUL+filehash tree digest: `cf6109f3f97f033b04ca1a1c7813af73ec87649c7c3776d86497efddd04e98c1`.
- Fresh B Tauri Release exe supplied by Lead: `D:/qio-dev/QIO_Phase3B_Acceptance/build/native-B/qio-B.exe`, 24,975,360 bytes, SHA-256 `7479be5cd8669da4fc45924c4570242db03ef5b56b1f44e904b49cca845f12b` (verified by harness). Historical Phase 3A exes are NOT used as round-B/T evidence.
- Headless formal uses unmodified production dist served over loopback + real backend from own worktree source with isolated SQLite under `.evidence/phase3b-f/runtime` + local fake provider only. No real user DB, no external API. Headless Edge is explicitly NOT Windows Tauri Release/WebView2 data.
- Timing is isolated from screenshots, heap, logs, geometry: timed region records only pointer/wheel events and rAF timestamps; observation phase runs separately after timing.

## Harness self-check
- `phase3b_f_core_test.py`: 13/13 green (independent world viewport math, positive-area intersection, accounting union, missing/duplicate/overlap, stats, >10% suspect regression extension, artifact hash fail-closed).
- Isolated browser smoke B: fresh production dist + real backend + fake provider; 100 full cards mounted, expectedVisible=20 from raw dataset+measured CSS transform/viewport, missing=0, duplicate=0, no page errors, no external requests; screenshot `.evidence/phase3b-f/smoke-b/smoke-b-board.png` (SHA-256 `3e63387dac207e7cd55c9e5426e89e9d2c4b7e06c5b845e9df3dcc07cae0d850`).

## Baseline B — fixed visible 20, total cards 100..2000 (headless production browser)
Raw: `.evidence/phase3b-f/baseline/f-fixedvisible-B/raw.json` (local ignored evidence). Committed summary: `baseline/f-fixedvisible-B/summary.json`.
Matrix: 5 scenarios × (1 warmup + 10 valid) = 55 samples, 0 invalid, 0 errors. Fresh browser context per sample; real backend state reset before each sample; viewport 1600×900, DPR 1, Edge 159.0.4402.55 headless.

| Scenario | expectedVisible | fullMounted | missing | duplicate | openMs median | drag eventMs median | pan eventMs median | zoom driverWallMs median | zoom maxFrameGap median | JS heap after GC MiB | DOM nodes | JS listeners |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fv100 | 20 | 100 | 0 | 0 | 2176.5 | 591.9 | 539.0 | 659.4 | 64.95 | 12.26 | 4854 | 1977 |
| fv250 | 20 | 250 | 0 | 0 | 2534.1 | 768.9 | 958.3 | 778.8 | 174.85 | 20.30 | 11454 | 4527 |
| fv500 | 20 | 500 | 0 | 0 | 2484.6 | 1256.0 | 1455.1 | 1243.1 | 342.60 | 33.69 | 22454 | 8777 |
| fv1000 | 20 | 1000 | 0 | 0 | 3063.5 | 2224.5 | 2367.1 | 1707.2 | 317.75 | 60.18 | 44454 | 17277 |
| fv2000 | 20 | 2000 | 0 | 0 | 3892.9 | 4289.7 | 4113.5 | 2785.6 | 531.50 | 113.01 | 88454 | 34277 |

All 50 valid samples: coverageComplete=true, missing=0, duplicateCount=0, pageErrors=0, externalRequests=0. Baseline mounts all cards (fullMounted=total), as expected for unoptimized B; qio_formal does NOT require fullMounted===expectedVisible. `buffered` = fullMounted − expectedVisible (80/230/480/980/1980). `lightweightPainted`=0 (no lightweight canvas in B). `actualVisible`=20.

Interface deviations / notes:
- `openMs` is navigation→board-ready (includes app boot), not a pure click-to-mount metric; pure mount/stable split remains a gap.
- drag/pan use pointerdown→pointerup eventMs; zoom has no pointerdown/up so uses driver wall time and rAF max gap. All are headless browser numbers, not desktop.
- Screenshots for warmup/first valid samples saved under local evidence; formal timing did not include screenshot/heap/log/geometry calls.

## Baseline B — density fixed total 1000, varying visible (headless production browser)
Raw: `.evidence/phase3b-f/baseline/f-density-B/raw.json`; committed summary `baseline/f-density-B/summary.json`. Board viewport 1600×900 (page 1656×1026), DPR 1, Edge headless. Continuous 40-col grid; independent expectedVisible exact 12/20/56/90/255/1000 at scales 1.8/1.4/.75/.6/.36 and viewAll.

| Scenario | expectedVisible | fullMounted | missing | duplicate | valid | openMs median | drag eventMs median | pan eventMs median | zoom driverWallMs median | heap MiB | DOM nodes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| density1000_d12 | 12 | 1000 | 0 | 0 | 4 (6 contaminated excluded) | 3289.8 | 2525.9 | 2341.5 | 1511.5 | 60.46 | 44454 |
| density1000_d20 | 20 | 1000 | 0 | 0 | 10 | 3423.1 | 2360.7 | 2256.2 | 1448.4 | 60.47 | 44454 |
| density1000_d56 | 56 | 1000 | 0 | 0 | 10 | 3632.7 | 2449.0 | 2625.3 | 1697.4 | 60.43 | 44454 |
| density1000_d90 | 90 | 1000 | 0 | 0 | 10 | 3569.8 | 2520.7 | 2439.6 | 1776.4 | 60.45 | 44454 |
| density1000_d255 | 255 | 1000 | 0 | 0 | 10 | 4018.5 | 2859.5 | 2404.4 | 1754.4 | 60.49 | 44454 |
| density1000_d1000_viewall | 1000 | 1000 | 0 | 0 | 10 | 4340.2 | N/A | N/A | 3433.9 | 58.01 | 44353 |

All clean valid samples: coverageComplete=true, missing=0, duplicate=0, pageErrors=0, externalRequests=0. d1000_viewall setup click reached scale .142749 and independent expectedVisible=1000; timed actions only zoom (no drag/pan at all-visible density). d12 warmup + valid rounds 1-6 overlapped Lead focused tests 02:37–02:39 and are marked contaminated/excluded; clean d12 rerun pending. d20..d1000 started >=02:41 clean.

## Optimized T candidate e5c42dc6 — fixed visible 20, total cards 100..2000 (candidate reference only; superseded by final 6c017024)
Candidate T provenance: source `e5c42dc6a5a7d6e4112f10777027c1e780ad2972` (superseded by final T 6c017024; final T fixed-visible not rerun); dist `D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-T`, 429 files, 20,093,598 bytes; Lead manifest SHA-256 `6561238fdd150d0f7550e67d9f179325bf59a5569e4dd241ca9aa69d7448a13c`; my independent tree digest `c460b04d7bb93252ed1146886ac10076ccf6c7c077f937343021bdf9a8aaaadd`; index.html SHA-256 `cd6850b0211b48ef82b993d7b2dcb2418033f17106cdce0968a69c1dd44d301d`. Raw `.evidence/phase3b-f/optimized/f-fixedvisible-T/raw.json`; committed summary `optimized/f-fixedvisible-T/summary.json`.

| Scenario | expectedVisible | fullMounted | lightweightPainted | buffered | missing | duplicate | valid | drag eventMs | pan eventMs | zoom driverWallMs | heap MiB | DOM nodes | listeners |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fv100 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 536.0 | 522.1 | 672.8 | 8.01 | 719 | 384 |
| fv250 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 563.6 | 682.6 | 695.6 | 8.89 | 719 | 384 |
| fv500 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 607.3 | 569.8 | 666.6 | 10.30 | 719 | 384 |
| fv1000 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 1080.0 | 703.9 | 610.4 | 13.16 | 719 | 384 |
| fv2000 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 1375.0 | 562.9 | 695.4 | 19.08 | 719 | 384 |

All 50 valid samples: coverageComplete=true, missing=0, duplicate=0, pageErrors=0, externalRequests=0. T mounts only 20 full cards at scale 1 (full mode), no lightweight canvas paint (canvas nonzero pixels=0). Compared with B: drag/pan/zoom medians mostly lower; fv100 zoom ratio 1.02 within noise; heap and DOM/listeners dramatically lower and constant DOM/listeners. This is single-version T batch, not yet strict B→T→T→B alternating; alternating runner implemented but not run.

## Optimized T candidate e5c42dc6 — density fixed total 1000 (candidate reference only)
Raw `.evidence/phase3b-f/optimized/f-density-T/raw.json`; committed summary `optimized/f-density-T/summary.json`. Candidate source e5c42dc6 was superseded by final T 6c017024; these numbers are candidate reference only, not final T acceptance. 66 samples, 0 errors; 2 samples (d12 round7, d90 round9) had pre-observation full0/lite0 before render settled and post-observation coverage true; marked invalid (harness timing issue, not counted). Clean valid counts: d12 9, d20 10, d56 10, d90 9, d255 10, d1000_viewall 10.

| Scenario | expectedVisible | fullMounted | lightweightPainted | buffered | missing | duplicate | valid | drag eventMs | pan eventMs | zoom driverWallMs | heap MiB | DOM nodes | listeners |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| density1000_d12 | 12 | 16 | 0 | 4 | 0 | 0 | 9 | 1120.7 | 648.1 | 788.9 | 13.47 | 851 | 435 |
| density1000_d20 | 20 | 25 | 0 | 5 | 0 | 0 | 10 | 969.2 | 739.7 | 759.3 | 13.53 | 851 | 435 |
| density1000_d56 | 56 | 81 | 0 | 25 | 0 | 0 | 10 | 935.2 | 739.1 | 1006.3 | 13.85 | 851 | 435 |
| density1000_d90 | 90 | 121 | 0 | 31 | 0 | 0 | 9 | 1366.2 | 758.4 | 650.9 | 14.08 | 981.5 | 486 |
| density1000_d255 | 255 | 0 | 255 | 0 | 0 | 0 | 10 | N/A | 1061.8 | 807.7 | 13.90 | 1935 | 814 |
| density1000_d1000_viewall | 1000 | 0 | 1000 | 0 | 0 | 0 | 10 | N/A | N/A | 797.1 | 11.49 | 356 | 203 |

Lightweight painted counts are independent Canvas getImageData alpha pixel sampling (not internal counters); d255 lite255, d1000 lite1000. d1000_viewall setup click reached expectedVisible=1000. Final T 6c017024 dist manifest `91e7d373b7bc2c869a75f960434e9fe159e484779203e51cad347774c52275b8` (429 files, 20,092,944 bytes; my tree digest `e036f6c27692681b87fbae1d39b891765f81866cb3ab130aa29b59a40958e441`); final Tauri exe SHA-256 `e16217b345e6447f9c5f837e9e7671867bf6b4059e7204642d741a9234cde322` (24,991,744 bytes).

## Final T 6c017024 — mixed 100/250/500 (headless production browser)
Final T provenance: source `6c01702424a90ad622c7ac28022d5bb8daaf238c`; dist manifest `91e7d373b7bc2c869a75f960434e9fe159e484779203e51cad347774c52275b8` (429 files, 20,092,944 bytes); my tree digest `e036f6c27692681b87fbae1d39b891765f81866cb3ab130aa29b59a40958e441`. Raw `.evidence/phase3b-f/optimized/f-mixed-T/raw.json`; committed summary `optimized/f-mixed-T/summary.json`. 33 samples (1 warmup+10 valid each), 0 errors. Local synthetic attachments uploaded through real backend: 7 created (5 PNG incl tiny/square/wide/tall/extreme, PDF, TXT), 0 failed; missing-file cards intentionally reference absent IDs; no external API.

| Scenario | expectedVisible | fullMounted | lightweightPainted | buffered | missing | duplicate | valid | openMs median | drag eventMs | pan eventMs | zoom driverWallMs | heap MiB | DOM nodes | listeners |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| mixed100 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 5605.2 | 986.3 | 648.6 | 773.5 | 9.44 | 948 | 449 |
| mixed250 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 5976.8 | 670.8 | 635.0 | 753.6 | 10.84 | 948 | 449 |
| mixed500 | 20 | 20 | 0 | 0 | 0 | 0 | 10 | 6277.7 | 949.0 | 627.8 | 885.4 | 13.25 | 948 | 449 |

All 30 valid samples: coverageComplete=true, missing=0, duplicate=0, pageErrors=0, externalRequests=0. Final T fixed-visible/density were NOT rerun on 6c017024; the e5c42dc6 fixed-visible/density tables above are candidate reference only. Final T desktop smoke below confirms 6c017024 Release loads.

## Desktop final T smoke — true Windows Tauri Release + WebView2
Final T exe `D:/qio-dev/QIO_Phase3B_Acceptance/build/native-T/qio-T.exe` copied to own runtime; SHA-256 verified `e16217b345e6447f9c5f837e9e7671867bf6b4059e7204642d741a9234cde322` (24,991,744 bytes). Clean isolated run `desktop/f-T-smoke/summary.json`: own WebView2 user-data-dir verified via cmdline, default profile mtime unchanged, model pack status ok/no download. 100 total cards, expectedVisible=20, actualVisible=20, fullMounted=20, lightweightPainted=0, buffered=0, missing=0, duplicate=0, coverageComplete=true, pageErrors=0. Screenshot SHA-256 `ed9251ac58be3ad251bb2b93652d77348c04ef04e34160561f017ae75df491de` (same as B smoke at scale 1 full mode). Process categories qio_main 1, webview2 6, backend 2, other 1.

## Desktop B smoke — true Windows Tauri Release + WebView2
- Fresh B exe copied to own ignored runtime; SHA-256 verified `7479be5cd8669da4fc45924c4570242db03ef5b56b1f44e904b49ccea845f12b`.
- Clean isolated run (`desktop/f-B-smoke/summary.json`): absolute QIO_DATA_DIR; `WEBVIEW2_USER_DATA_FOLDER` verified via live `msedgewebview2.exe` cmdline -> own `.evidence/.../webview/EBWebView`; default WebView profile mtime unchanged; local model cache prepopulated with correct pack fingerprint -> qio.log model status ok, no download lines. 100 full cards, expectedVisible=20, actualVisible=20, fullMounted=100, lightweightPainted=0, buffered=80, missing=0, duplicate=0, pageErrors=0. Screenshot SHA-256 `ed9251ac58be3ad251bb2b93652d77348c04ef04e34160561f017ae75df491de`. Process categories: qio_main 1, webview2 6, backend 2, other 1. This is a smoke, not D0..D5 formal desktop matrix.
- Incident disclosure: early desktop probes had relative QIO_DATA_DIR (wrote under Lead native-B/.evidence; moved to own evidence and removed from Lead dir), Release ignores QIO_WEBVIEW_DATA_DIR (default WebView cache touched), and missing bundled model caused one actual model-pack download (55MB) before guard. No real user DB touched. Final clean run above has none of these; browser formal B data unaffected (externalRequests=0).

## Remaining work / gaps (honest status at this commit)
- NOT TESTED / PARTIAL: B mixed 100/250/500 baseline not run; zoom threshold roundtrips (100→25→100 etc) not run; desktop D0..D5 formal matrix (>=10 valid per op) not run — only clean B/T desktop smokes; strict B→T→T→B alternating not run — single-version batches only; 1500-op/60-min endurance not run — harness implemented (`phase3b_f_endurance.py`, leak observer) but no valid endurance samples; dedicated memory/visual summaries partial (heap/DOM/listeners/screenshots captured in formal observation, no separate visual pixel-diff report). Final T fixed-visible/density not rerun on 6c017024; candidate e5c42dc6 reference only.
- T production SHA/dist/exe not yet provided; no optimized claims made.