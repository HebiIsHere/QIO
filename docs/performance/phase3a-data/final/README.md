# Phase 3A final acceptance data

Scripts, compact summaries and verification tools for the QIO 0.3.8 Phase 3A final supplementary acceptance.

## Layout
- `accelerated-memory/`: coordinate-only 1,500-operation accelerated memory harness, self-check, H0–H3 snapshot analysis, summary and report.
- `desktop-performance/`: real Tauri Release WebView2 harness, deterministic datasets, D0–D3 matrix, S1/S5, S4 three-condition zoom, resources, visual capture, summary and report.
- `verify_acceptance.py`: independent verifier; re-reads raw records, recomputes medians, checks sample counts, identity/reload/restart, snapshot presence, script hygiene, binary hashes, screenshots and resource stages.
- `make_final_report.py`: builds `summary/acceptance-summary.json` and `report.html` from raw data.
- `acceptance-summary.json`, `verification.json`: compact structured summary and verifier output.

## Reproduce
Python 3.12: `C:/Users/zxy/AppData/Local/Programs/Python/Python312/python.exe`.
Raw data and screenshots remain under `D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-A` and `Agent-B` (not committed). Run:
`python docs/performance/phase3a-data/final/verify_acceptance.py --acceptance-root D:/qio-dev/QIO_Phase3A_Final_Acceptance`.
The desktop harness needs the historical Tauri Release binaries and sidecar under `D:/qio-dev/QIO_Phase3A_Closeout/raw/build`; S was rebuilt from `fd75a29e` source + S dist in Agent-B's own directory. On this machine C: temp was full; set `TEMP/TMP` to a D: directory for PyInstaller sidecar extraction. `BackendAPI` retries `qio_backend_info` for up to 30 s.

## Notes
- No production code was modified; only test scripts, acceptance data and docs.
- Full 60-minute endurance is DEFERRED to after Phase 3B and was not run.
- Invalid harness-artifact rounds and S4 startup-failure attempts are preserved in raw data and excluded from valid statistics.
