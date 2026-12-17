# 复现 Agent C R5 小样本探针对比（需要先按 Lead 互斥协议占用 qio_perf_mutex.ps1 -Name agent-c）。
# 原始大日志/构建产物留在 D:/qio-dev/QIO_Phase3B_Closeout/raw/agent-c-probe，不入库。
# 前置：本地已有 agent-c-probe/probe-frontend-S? 实际为 probe-frontend（S 打点副本）与 probe-frontend-T（T 打点副本）已构建的 dist-probe-S / dist-probe-T。
$probe = 'D:/qio-dev/QIO_Phase3B_Closeout/raw/agent-c-probe'
$py = 'C:/Users/zxy/AppData/Local/Programs/Python/Python312/python.exe'
& $py "$probe/probe_s.py" --dist "$probe/dist-probe-S" --out "$probe/raw-s-probe.json" --scenarios drag-pan-zoom,lite-cache
& $py "$probe/probe_s.py" --dist "$probe/dist-probe-T" --out "$probe/raw-t-probe.json" --scenarios drag-pan-zoom,lite-cache
& $py "$probe/extract_summary.py"