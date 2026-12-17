# Agent E 独立验收（第三阶段 B 收尾）

本目录只包含独立验收脚本、精简证据与报告；不修改任何 `frontend/src` 生产代码。

- 报告：[e-acceptance-report.md](e-acceptance-report.md)
- 脚本：`scripts/`（真实浏览器 Playwright/Edge headless + 独立 Python 预期计算 + 随机差分 + 业务数据保护）
- 精简证据：`evidence/`（B/S 结果摘要、R4 日志摘录、关键截图）
- 大文件/原始日志/全部截图：`D:\qio-dev\QIO_Phase3B_Closeout\raw\e-*` 与 `screenshots\e-*`（本地保留，不入库）

## 被测版本与制品

| 标识 | commit | 独立 dist | manifest SHA256 |
| --- | --- | --- | --- |
| B | `940f95fd2779a7eab06fac6c712c61b68ed4c18a` | `D:\qio-dev\QIO_Phase3B_Acceptance\build\dist-B`（复用，已用 `artifact_manifest.py` 复核） | `6b66b7d86d9c5ebd23530a5ae5102cf9abc1128db08d238bcbf3d1a5e11885c6`（429 files / 20027490 bytes） |
| S | `50278e5b69d0ca56e035ae296d02fbb998797732` | `D:\qio-dev\QIO_Phase3B_Closeout\build\S`（Agent E 从 S worktree 独立 `vite build`） | `a385fb1b9abebcf8f729301e746683a46d041edd5b2c321a10c042ee5b0ee3ac`（429 files / 20095876 bytes） |
| T | `584a4f87ba860f410a5408b56c5c2339fa465bdd` | `D:\qio-dev\QIO_Phase3B_Closeout\build\T`（Lead 构建）；独立复核 `build\T-e` | `b8dde18683d520684278ee0f6162055e403ec305a34e27b67b587e197659ebd7`（429 files / 20114318 bytes） |

## 运行方式（真实浏览器）

```powershell
# 必须持有互斥锁；脚本自身用随机本地端口 + 同源 /api fixture，不占用 8734 真实后端
& D:\qio-dev\QIO_Phase3B_Closeout\scripts\qio_perf_mutex.ps1 -Action acquire -Name agent-e -WaitSeconds 120 -TtlMinutes 30
cd docs\performance\phase3b-data\closeout\scripts
py -3.12 phase3b_e_probe4.py --dist D:\qio-dev\QIO_Phase3B_Closeout\build\T --out D:\qio-dev\QIO_Phase3B_Closeout\raw\e-r1 --tag T
py -3.12 phase3b_e_r2.py --dist ... --out ... --tag T --which all
py -3.12 phase3b_e_r3.py --dist ... --out ... --tag T
py -3.12 phase3b_e_random.py --dist ... --out ... --tag T --combos 220
py -3.12 phase3b_e_bizdata.py --dist ... --out ... --tag T
& D:\qio-dev\QIO_Phase3B_Closeout\scripts\qio_perf_mutex.ps1 -Action release -Name agent-e
```

说明：`phase3b_e_probe4.py` 是 R1 的 B/S/T 差分矩阵（每档独立新浏览器上下文，真实 `page.mouse.*`）；`phase3b_e_r1r2.py` 是 B 的合并版（S/T 因 S 的缓存视图恢复时序，改用每档新上下文）。
## 精简证据（evidence/）

- `B-r1r2-results.json`、`T5-r1-probe-matrix.json`、`S-r2-results.json`、`T-r2-results.json`、`S-r3-results.json`、`T-r3-results.json`、`T-titleprobe.json`、`S-biz-data.json`、`T-biz-data.json`、`T-random-module.log`、`r4-S-*.log`、`r4-T-targeted.log`。
- `screenshots/`：B/S/T 关键截图（25% 拖动/双击、0.4/0.25 文件卡标题、T 1.0/0.4/0.25 多卡类型）。
- 大日志/全部 16 帧截图/原始数据：`D:\qio-dev\QIO_Phase3B_Closeout\raw\e-*`（本地保留）。

## 最终 T 收尾摘要（Lead）

- 最终 T = 89f66129c08367a5ff62e3e0a226d54547c47ce5；frontend/src tree 0d2f8189…；dist manifest e742af87…；exe 4b29ad43…；sidecar d3bbe07c…。
- 定向回归：35 files / 376 tests（phase3b-*）与 25 files / 376 tests（既有定向）全绿；vue-tsc exit 0；Vite 与 Tauri Release 构建成功；最终 T 桌面 clean smoke ok=true（20/20、pageErrors 0）。
- R1–R5 生产修复与 R4/R6 工具修复已集成；R7 Windows D0–D5 正式矩阵、R8 最终 T 60 分钟耐久、最终 T 正式性能矩阵未完成，标 NOT TESTED/PARTIAL。
- E 的 T 验收证据采集于 584a4f87（与最终 T 89f66129 仅差行尾空格/README 空行清理）；完整报告：docs/performance/phase3b-closeout.md。
