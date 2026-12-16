# Phase 3A closeout data (summary only)

Full raw data, heap snapshots, screenshots, recordings and ZIP are kept locally at `D:\qio-dev\QIO_Phase3A_Closeout\`. This directory keeps reproducible scripts and structured summaries only; no heap snapshots, build binaries, test databases or screenshots are committed.

- `matrix-BT-summary.json`: B/T core matrix S4-S8, 10 valid samples per version/scenario + 1 warmup, alternating B,T,T,B.
- `matrix-ST-S1S5-summary.json`: S/T alternating retest for S1 and S5, 10 valid samples per version/scenario.
- `T-60min-summary.json`: final T 60-minute endurance summary (3603.6s, 1352 actions, final GC clean).
- `scripts/endurance_v2.py`: clean endurance harness (primitive-returning evaluate polling, coordinate input, no undisposed Playwright handles).
- `scripts/matrix_compare.py`: alternating B/T matrix driver.
- `scripts/leak_isolation.py`: fresh-context memory isolation driver.
- `scripts/summarize_closeout.py`, `scripts/make_html.py`: summary and HTML report generators.

Final T production code: `c9cd5f842633fcc1dcca2fcf5b8bffbba009526c`. Full report: `D:\qio-dev\QIO_Phase3A_Closeout\report.md` and `report.html`.
