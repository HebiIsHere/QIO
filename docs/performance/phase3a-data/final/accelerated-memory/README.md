# Accelerated memory acceptance (Agent A)

Scripts and compact summaries for the QIO 0.3.8 Phase 3A final accelerated memory acceptance.

## Files
- `endurance_v3.py`: coordinate-only headless Chrome harness. `--selfcheck` runs A4; `--formal` runs 1,500 valid operations, samples every 100, H0–H3 natural/GC snapshots.
- `qio_env.py`: isolated environment (real production dist-T static server + real Python backend + local fake provider + temporary SQLite).
- `performance_lock.py`: cross-process performance lock (copy to `D:/qio-dev/QIO_Phase3A_Final_Acceptance/runtime/performance_lock.py` or adjust `sys.path` in `endurance_v3.py`).
- `harness-self-check.json`: A4 self-check result (passed=true).
- `summary.json`: compact formal-run summary (samples, snapshots, checks, version metadata; full ops list omitted).
- `snapshots-analysis/H*-analysis.json`: H0–H3 GC/natural heap snapshot analysis.
- `report.md`: Agent A report (Lead compiled from Agent A's analysis outputs and raw data).

## Usage
Python 3.12 with Playwright and psutil:
`C:/Users/zxy/AppData/Local/Programs/Python/Python312/python.exe`.
The harness expects the acceptance root at `D:/qio-dev/QIO_Phase3A_Final_Acceptance` and the production dist at `D:/qio-dev/QIO_Phase3A_Closeout/raw/build/dist-T`; adjust `qio_env.py` paths for another machine. It acquires `performance.lock` (owner Agent-A) around formal runs and releases in `finally`.

## Evidence and invalid runs
- Formal raw: `Agent-A/raw/lead/endurance-v3.json`, `formal-result.json`, `harness-self-check.json`.
- Heap snapshots (local only, not committed): `Agent-A/snapshots/lead/H0..H3-{natural,gc}.heapsnapshot`.
- Invalid harness-artifact rounds (not product results): `Agent-A/raw/lead/invalid-*` and `Agent-A/snapshots/lead/invalid-*` (Playwright locator/console retention of old DOM; see report).
- Full 60-minute endurance: DEFERRED to after Phase 3B; not run in this round.
