# QIO Phase 3B — Agent F independent performance report (in progress)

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

## Desktop B smoke — true Windows Tauri Release + WebView2
- Fresh B exe copied to own ignored runtime; SHA-256 verified `7479be5cd8669da4fc45924c4570242db03ef5b56b1f44e904b49ccea845f12b`.
- Clean isolated run (`desktop/f-B-smoke/summary.json`): absolute QIO_DATA_DIR; `WEBVIEW2_USER_DATA_FOLDER` verified via live `msedgewebview2.exe` cmdline -> own `.evidence/.../webview/EBWebView`; default WebView profile mtime unchanged; local model cache prepopulated with correct pack fingerprint -> qio.log model status ok, no download lines. 100 full cards, expectedVisible=20, actualVisible=20, fullMounted=100, lightweightPainted=0, buffered=80, missing=0, duplicate=0, pageErrors=0. Screenshot SHA-256 `ed9251ac58be3ad251bb2b93652d77348c04ef04e34160561f017ae75df491de`. Process categories: qio_main 1, webview2 6, backend 2, other 1. This is a smoke, not D0..D5 formal desktop matrix.
- Incident disclosure: early desktop probes had relative QIO_DATA_DIR (wrote under Lead native-B/.evidence; moved to own evidence and removed from Lead dir), Release ignores QIO_WEBVIEW_DATA_DIR (default WebView cache touched), and missing bundled model caused one actual model-pack download (55MB) before guard. No real user DB touched. Final clean run above has none of these; browser formal B data unaffected (externalRequests=0).

## Remaining work / gaps (honest status at this commit)
- B density (fixed 1000 varying visible), zoom threshold roundtrips, mixed 100/250/500 with attachments, desktop D0..D5 formal matrix, memory/visual dedicated summaries, T optimized and B→T→T→B alternating, 1500-op/60-min endurance: NOT yet measured in this report.
- T production SHA/dist/exe not yet provided; no optimized claims made.