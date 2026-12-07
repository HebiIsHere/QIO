# -*- coding: utf-8 -*-
"""R29 独立验收：隔离服务启动器（后端 8755 / 前端 5321 / 假厂商 8796）。

数据目录固定为本 worktree 的 _evidence-data（由 seed_data.py 写入），
日志与 pid 写在 docs/r29-evidence/_run/。只在本 worktree 内运行。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
RUN = ROOT / "docs" / "r29-evidence" / "_run"
DATA = ROOT / "_evidence-data"
PY = ROOT / "backend" / ".venv" / "Scripts" / "python.exe"
NODE = r"C:\Program Files\nodejs\node.exe"
PORTS = {"backend": 8755, "vite": 5321, "fake": 8796}


def port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.6)
        try:
            sock.connect(("127.0.0.1", port))
            return True
        except OSError:
            return False


def wait_http(url: str, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.4)
    return False


def main() -> int:
    RUN.mkdir(parents=True, exist_ok=True)
    for name, port in PORTS.items():
        if port_open(port):
            print("端口 %d 已被占用（%s）：先运行 stop_servers.py" % (port, name))
            return 2

    backend_env = dict(os.environ)
    backend_env["PYTHONPATH"] = str(BACKEND / "src")
    backend_env["QIO_DATA_DIR"] = str(DATA)
    backend_env["QIO_PORT"] = str(PORTS["backend"])
    backend_env["QIO_DEV_INSECURE"] = "1"
    backend_env["QIO_ENABLE_TEST_EVENTS"] = "1"

    backend_log = open(RUN / "backend.log", "w", encoding="utf-8")
    vite_log = open(RUN / "vite.log", "w", encoding="utf-8")
    fake_log = open(RUN / "fake-provider.log", "w", encoding="utf-8")

    fake = subprocess.Popen(
        [str(PY), str(ROOT / "scripts" / "e2e_fake_provider.py"), "--port", str(PORTS["fake"])],
        cwd=str(ROOT), stdout=fake_log, stderr=subprocess.STDOUT, env=backend_env,
    )
    backend = subprocess.Popen(
        [str(PY), "-m", "uvicorn", "agent.main:create_app", "--factory",
         "--host", "127.0.0.1", "--port", str(PORTS["backend"]), "--log-level", "warning"],
        cwd=str(BACKEND), env=backend_env, stdout=backend_log, stderr=subprocess.STDOUT,
    )
    vite_env = dict(os.environ)
    vite_env["VITE_QIO_BACKEND_URL"] = "http://127.0.0.1:%d" % PORTS["backend"]
    vite = subprocess.Popen(
        [NODE, "node_modules/vite/bin/vite.js", "--port", str(PORTS["vite"]),
         "--strictPort", "--host", "127.0.0.1"],
        cwd=str(FRONTEND), env=vite_env, stdout=vite_log, stderr=subprocess.STDOUT,
    )
    (RUN / "pids.json").write_text(json.dumps({
        "backend": backend.pid, "vite": vite.pid, "fake": fake.pid,
    }), encoding="utf-8")

    backend_ok = wait_http("http://127.0.0.1:%d/api/health" % PORTS["backend"], 40)
    vite_ok = wait_http("http://127.0.0.1:%d/" % PORTS["vite"], 40)
    fake_ok = wait_http("http://127.0.0.1:%d/__health" % PORTS["fake"], 20)
    alive = {"backend": backend.poll() is None, "vite": vite.poll() is None,
             "fake": fake.poll() is None}
    print(json.dumps({
        "ports": PORTS, "backend_ok": backend_ok, "vite_ok": vite_ok,
        "fake_ok": fake_ok, "alive": alive,
        "urls": {"ui": "http://127.0.0.1:%d/#/interactive" % PORTS["vite"],
                 "api": "http://127.0.0.1:%d" % PORTS["backend"],
                 "fake": "http://127.0.0.1:%d" % PORTS["fake"]},
    }, ensure_ascii=False))
    if not (backend_ok and vite_ok and fake_ok and all(alive.values())):
        for log_name in ("backend.log", "vite.log", "fake-provider.log"):
            tail = (RUN / log_name).read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            print("--- %s ---" % log_name)
            print("\n".join(tail))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
