# -*- coding: utf-8 -*-
"""Collect Agent-B environment/build metadata (lightweight, no Tauri launch)."""
import os, sys, json, platform, subprocess, hashlib, datetime, ctypes
from pathlib import Path
import psutil
AGENT_B = Path(r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-B')
def sha(p):
    h = hashlib.sha256(); f = open(p, 'rb')
    for c in iter(lambda: f.read(1024*1024), b''): h.update(c)
    f.close(); return h.hexdigest()
def run(cmd):
    try: return subprocess.run(cmd, capture_output=True, text=True, timeout=20, encoding='utf-8', errors='ignore').stdout.strip()
    except Exception as ex: return 'ERR ' + str(ex)[:200]
out = {'capturedAt': datetime.datetime.now().astimezone().isoformat(timespec='seconds'), 'agent': 'Agent-B', 'host': {'platform': platform.platform(), 'osVersion': platform.version(), 'machine': platform.machine(), 'processor': platform.processor(), 'cpuCountLogical': psutil.cpu_count(logical=True), 'cpuCountPhysical': psutil.cpu_count(logical=False), 'cpuFreqMHz': (psutil.cpu_freq().max if psutil.cpu_freq() else None), 'memoryTotalBytes': psutil.virtual_memory().total, 'memoryAvailableBytes': psutil.virtual_memory().available}, 'python': {'version': sys.version, 'executable': sys.executable, 'playwright': run([sys.executable, '-c', 'import playwright; print(playwright.__version__ if hasattr(playwright, "__version__") else "unknown")']), 'psutil': psutil.__version__}, 'gpu': run(['powershell', '-NoProfile', '-Command', "Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,AdapterRAM | ConvertTo-Json -Compress"]), 'display': run(['powershell', '-NoProfile', '-Command', "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Screen]::PrimaryScreen.Bounds | ConvertTo-Json -Compress"]), 'builds': {}}
for v, fn in [('B', 'native-B/qio-B.exe'), ('T', 'native-T/qio-T.exe'), ('S', 'native-S/qio-S.exe')]:
    p = AGENT_B / 'raw' / 'desktop' / fn; out['builds'][v] = {'path': str(p), 'bytes': p.stat().st_size, 'sha256': sha(p)}
side = AGENT_B / 'raw' / 'desktop' / 'native-B' / 'qio-backend.exe'; out['builds']['sidecar'] = {'path': str(side), 'bytes': side.stat().st_size, 'sha256': sha(side)}
out['builds']['S_build'] = json.loads((AGENT_B / 'raw' / 'desktop' / 's-build' / 'build.json').read_text(encoding='utf-8')) if (AGENT_B / 'raw' / 'desktop' / 's-build' / 'build.json').exists() else None
out['git'] = {'worktree': 'D:/qio-dev/worktrees/qio-p3a-final', 'head': run(['git', '-C', 'D:/qio-dev/worktrees/qio-p3a-final', 'rev-parse', 'HEAD']), 'branch': run(['git', '-C', 'D:/qio-dev/worktrees/qio-p3a-final', 'branch', '--show-current']), 'diff_T_to_H_src': run(['git', '-C', 'D:/qio-dev/worktrees/qio-p3a-final', 'diff', '--stat', 'c9cd5f842633fcc1dcca2fcf5b8bffbba009526c..22d7bd1d282d06d75533425fd236768ebd37a618', '--', 'frontend/src', 'backend/src'])}
out['webview2'] = {'runtimeVersionFromCloseoutEnvironment': '158.0.4370.61', 'cdpBrowserObserved': 'Edg/159.0.4402.55', 'note': 'CDP /json/version Browser is Edge/WebView2 Chromium 159; runtime version from closeout environment.json 158.0.4370.61; both recorded.'}
out['tauriWindow'] = {'innerWidth': 1200, 'innerHeight': 800, 'dpr': 2, 'outerWidth': 1201, 'outerHeight': 801, 'note': 'observed via page.evaluate in real Tauri Release WebView2; Tauri main.rs inner_size(1200,800)'}
(AGENT_B / 'raw' / 'desktop' / 'environment.json').write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({k: out[k] for k in ['capturedAt', 'host', 'python', 'gpu', 'display', 'builds', 'git']}, ensure_ascii=False, indent=1)[:4000])