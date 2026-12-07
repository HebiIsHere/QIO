# -*- coding: utf-8 -*-
"""停止 R29 验收服务（pid 文件 + 真实端口确认）。"""
from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT / "docs" / "r29-evidence" / "_run"
PORTS = {"backend": 8755, "vite": 5321, "fake": 8796}


def port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.6)
        try:
            sock.connect(("127.0.0.1", port))
            return True
        except OSError:
            return False


def main() -> int:
    pids = {}
    if (RUN / "pids.json").exists():
        pids = json.loads((RUN / "pids.json").read_text(encoding="utf-8"))
    for name, pid in pids.items():
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Stop-Process -Id %s -Force -ErrorAction SilentlyContinue" % pid],
                       capture_output=True)
    busy = [name for name, port in PORTS.items() if port_open(port)]
    if busy:
        # 兜底：按端口找监听进程（Windows netstat），不假装成功
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True).stdout
        for name in busy:
            port = PORTS[name]
            for line in out.splitlines():
                if ":%d " % port in line and "LISTENING" in line:
                    pid = line.split()[-1]
                    subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True)
        busy = [name for name, port in PORTS.items() if port_open(port)]
    print("停止结果：", "全部端口不再响应" if not busy else "仍在监听：%s" % busy)
    return 0 if not busy else 1


if __name__ == "__main__":
    raise SystemExit(main())
