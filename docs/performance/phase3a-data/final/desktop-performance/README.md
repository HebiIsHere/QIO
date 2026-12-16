# Agent-B Windows desktop performance & visual final data

Scripts and compact summaries for QIO Phase 3A final acceptance (real Tauri Release WebView2).

Raw samples, screenshots, build logs and binaries remain under `D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-B/raw/` and are not committed.

## Scripts
- `qio_desktop_harness.py`: isolated Tauri Release launch, CDP connect, backend API, fake provider.
- `qio_datasets.py`: deterministic D0-D3 / S1 / S5 board datasets and semantic digests.
- `qio_formal.py`: real WebView2 CDP measurement harness (mount, drag, group drag, pan, zoom, click navigation, metrics, CPU/memory).
- `run_matrix.py`: D0-D3 B/T alternating matrix (B,T,T,B; 5 blocks; warmup).
- `run_s1s5.py`: S1 dragCard and S5 pan+zoom B/S alternating retest (B,S,S,B; 6 blocks; warmup).
- `run_s4.py`: D3 zoom B/S/T three preconditions (fresh, after_drag_pan, after_drag_pan_saved; B,S,T,T,S,B; 6 blocks; warmup).
- `run_resources.py`: B8 resource stages (startup, interactive mount, after drag, after zoom, back conversation, idle).
- `run_visual.py`: B7 real screenshots + geometry + pixel stats + B/T comparisons.
- `summarize.py`: recompute all statistics from raw JSON into `summary.json`.
- `build_s.py`: S Tauri Release build from fd75a29e source + S dist under performance.lock.
- `collect_environment.py`: environment/build metadata.

## Usage
Python 3.12: `C:/Users/zxy/AppData/Local/Programs/Python/Python312/python.exe`.
Formal runs acquire `runtime/performance_lock.py` (owner Agent-B, task windows-desktop-performance) and release in finally.
Raw samples: `Agent-B/raw/performance/*.json`; screenshots: `Agent-B/raw/screenshots/`; report: `Agent-B/report.md`.

## Final-round notes
- S4 `after_drag_pan_saved` main batch had 10 valid samples per version plus 2 invalid startup attempts per version (block 5, `QIO-LEASE-WRITE-FAILED` caused by C: temp full); a supplement with fresh isolated data dirs and `TEMP/TMP` on D: added 2 valid samples per version, reaching 12 valid per version. Invalid attempts are recorded in raw `invalidAttempts` and excluded from statistics.
- `BackendAPI` retries `qio_backend_info` for up to 30 s because Tauri can expose the page before the sidecar publishes its session token.
- `run_resources.py` and `run_visual.py` were run by Lead after the background Agent B terminated; raw outputs are `resources-BTS.json` and `visual-BT.json`.
