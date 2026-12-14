# -*- coding: utf-8 -*-
"""QIO 0.3.8 第一阶段 P2-3 · 真实应用端到端驱动（M4 成果卡 / R1 失败轮重试 / R2 续作重试入口）。

只做验证，不改产品代码，不联网、不用真实 API Key、不写真实用户数据目录：

* 真实前端（vite dev，加载本 worktree 的源码）
* 真实后端（uvicorn，QIO_DATA_DIR 指向本次运行独占的临时目录）
* 真实事件流（SSE）+ 真实浏览器（系统 Edge，CDP；本机没有 Playwright）
* 本机假厂商（lib/fake_provider.py，内容驱动的本地 OpenAI 兼容端点）

**结论边界**：所有「模型回复」都来自本机假厂商。它证明 QIO 自己的链路（门禁、续作、
事件、板面刷新、重试关联）是否走通，**不是真实模型 / 真实厂商验证**。

用法（在仓库任意位置执行；--worktree 默认取本文件所在仓库）::

    python docs/performance/tools/e2e/run_e2e.py selftest
    python docs/performance/tools/e2e/run_e2e.py all  --out <证据目录> --label S
    python docs/performance/tools/e2e/run_e2e.py up   --out <证据目录> --label S
    python docs/performance/tools/e2e/run_e2e.py flow --out <证据目录> --label S
    python docs/performance/tools/e2e/run_e2e.py down --out <证据目录> --label S
    python docs/performance/tools/e2e/run_e2e.py report --out <证据目录>

证据目录里会有：run.log、backend.log、vite.log、provider.log、provider-log.json、
flow-result.json、screenshots/、db-facts.json、summary.json、pids.json。

控制面（只绑 127.0.0.1，只服务本次运行的临时数据库，用于「答案已保存、续作未启动」
这条真实分支的**故障注入**，详见 README）：
    GET  /__health
    POST /__fault {"target": "qresume_turn_journal", "enabled": true|false}
    GET  /__db/question_group?group_id=...
    GET  /__db/turn_journal?turn_id=...
    GET  /__db/recent_turns?limit=10
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

E2E_ROOT = Path(__file__).resolve().parent
FLOW_SCRIPT = E2E_ROOT / "flow.mjs"
FAKE_PROVIDER = E2E_ROOT / "lib" / "fake_provider.py"
DEFAULT_WORKTREE = E2E_ROOT.parents[3]
NODE_CANDIDATES = [
    os.environ.get("QIO_NODE", ""),
    r"C:\Program Files\nodejs\node.exe",
    r"C:\Program Files (x86)\nodejs\node.exe",
]
TRIGGER_NAME = "e2e_qresume_turn_journal_abort"


def default_ports() -> dict:
    """默认端口避开主检出的 8734/5199，也避开上轮 e2e 的 8807/9488。"""
    return {"provider": 8817, "backend": 8756, "vite": 5188, "edge": 9497, "control": 8827}


def find_node() -> str:
    for candidate in NODE_CANDIDATES:
        if candidate and Path(candidate).exists():
            return candidate
    found = shutil.which("node")
    if found:
        return found
    raise SystemExit("找不到 node.exe（可用 QIO_NODE 指定）")


def find_python(worktree: Path) -> str:
    override = os.environ.get("QIO_PYTHON")
    candidates = []
    if override:
        candidates.append(override)
    candidates += [
        str(worktree / "backend" / ".venv" / "Scripts" / "python.exe"),
        str(worktree / "backend" / ".venv" / "bin" / "python"),
        sys.executable,
    ]
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        probe = subprocess.run(
            [candidate, "-c", "import fastapi, uvicorn, keyring"],
            capture_output=True, timeout=120,
        )
        if probe.returncode == 0:
            return candidate
    raise SystemExit("找不到装好后端依赖的解释器（可用 QIO_PYTHON 指定）")


class Log:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")

    def __call__(self, text: str = "") -> None:
        print(text, flush=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n")

    def step(self, text: str) -> None:
        self("")
        self("== " + text + " ==")


def http_json(url: str, *, method: str = "GET", body: dict | None = None, timeout: float = 60):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw else None)


def wait_http(url: str, timeout_s: float, *, log=None, label: str = "") -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status < 500:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.5)
    return False


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def port_owner(port: int) -> str:
    """报出占用者（不杀）：Windows 上用 Get-NetTCPConnection + Win32_Process。"""
    if os.name != "nt":
        return "port %d busy" % port
    query = (
        "Get-NetTCPConnection -LocalPort %d -State Listen -ErrorAction SilentlyContinue | "
        "ForEach-Object { $p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $_.OwningProcess); "
        "'pid=' + $_.OwningProcess + ' name=' + $p.Name + ' cmd=' + $p.CommandLine }" % port
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", query],
        capture_output=True, text=True, timeout=60,
    )
    return ((proc.stdout or "") + (proc.stderr or "")).strip() or ("port %d busy (owner unknown)" % port)


def kill_tree(pid: int | None) -> None:
    if not isinstance(pid, int) or pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=60)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None, timeout: float = 600):
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, env=env,
        capture_output=True, text=True, timeout=timeout,
    )


def clean_env(base: dict, temp: Path) -> dict:
    env = dict(base)
    env["TEMP"] = str(temp)
    env["TMP"] = str(temp)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(name, None)
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    env["no_proxy"] = env["NO_PROXY"]
    return env


class ControlServer:
    """本次运行的测试控制面：故障注入 + 只读数据库事实。只绑 127.0.0.1。"""

    def __init__(self, db_path: Path, port: int, log: Log) -> None:
        self.db_path = db_path
        self.port = port
        self.log = log
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.actions: list[dict] = []

    # -- sqlite ------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def fault_state(self) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND name = ?",
                (TRIGGER_NAME,),
            ).fetchone()
        return {"enabled": row is not None, "trigger": row["name"] if row else "", "sql": row["sql"] if row else ""}

    def set_fault(self, enabled: bool) -> dict:
        conn = self._connect()
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            if enabled:
                conn.execute(
                    "CREATE TRIGGER IF NOT EXISTS %s "
                    "BEFORE INSERT ON turn_journal "
                    "WHEN NEW.message LIKE '%%【问答续作】%%' "
                    "BEGIN SELECT RAISE(ABORT, 'e2e-injected continuation start failure'); END;"
                    % TRIGGER_NAME
                )
            else:
                conn.execute("DROP TRIGGER IF EXISTS %s" % TRIGGER_NAME)
        finally:
            conn.close()
        state = self.fault_state()
        action = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "action": "fault", "enabled": bool(enabled), "state": state}
        self.actions.append(action)
        self.log("[control] fault enabled=%s trigger_present=%s" % (enabled, state["enabled"]))
        return state

    def question_group(self, group_id: str) -> dict:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, instance_id, turn_id, topic_id, mode, delivery, board_id, "
                "submission_id, intro, questions, answers, state, answer_request_id, "
                "decline_request_id, continuation_turn_id, continuation_state, "
                "continuation_error, created_at, updated_at, answered_at, declined_at "
                "FROM question_groups WHERE id = ?",
                (group_id,),
            ).fetchone()
        finally:
            conn.close()
        return {"found": row is not None, "row": dict(row) if row is not None else None}

    def turn_journal(self, turn_id: str) -> dict:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT turn_id, message, topic_id, notify, status, reason, stopped_by, "
                "actions, created_at, updated_at, started_at, ended_at "
                "FROM turn_journal WHERE turn_id = ?",
                (turn_id,),
            ).fetchone()
        finally:
            conn.close()
        return {"found": row is not None, "row": dict(row) if row is not None else None}

    def recent_turns(self, limit: int) -> dict:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT turn_id, substr(message, 1, 80) AS message_head, status, reason, "
                "actions, created_at FROM turn_journal ORDER BY rowid DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        finally:
            conn.close()
        return {"rows": [dict(row) for row in rows]}

    # -- http --------------------------------------------------------------
    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _json(self, payload, status=200):
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                from urllib.parse import urlparse, parse_qs

                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                try:
                    if parsed.path == "/__health":
                        return self._json({"ok": True, "fault": server.fault_state()})
                    if parsed.path == "/__db/question_group":
                        return self._json(server.question_group((query.get("group_id") or [""])[0]))
                    if parsed.path == "/__db/turn_journal":
                        return self._json(server.turn_journal((query.get("turn_id") or [""])[0]))
                    if parsed.path == "/__db/recent_turns":
                        return self._json(server.recent_turns((query.get("limit") or ["10"])[0]))
                except Exception as exc:  # noqa: BLE001 - 控制面如实报错
                    return self._json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, status=500)
                return self._json({"ok": False, "error": "unknown path %s" % parsed.path}, status=404)

            def do_POST(self):
                from urllib.parse import urlparse

                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    body = {}
                try:
                    if parsed.path == "/__fault":
                        target = str(body.get("target") or "qresume_turn_journal")
                        if target != "qresume_turn_journal":
                            return self._json({"ok": False, "error": "unknown fault target %s" % target}, status=400)
                        state = server.set_fault(bool(body.get("enabled")))
                        return self._json({"ok": True, "fault": state})
                except Exception as exc:  # noqa: BLE001
                    return self._json({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, status=500)
                return self._json({"ok": False, "error": "unknown path %s" % parsed.path}, status=404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                status, _ = http_json("http://127.0.0.1:%d/__health" % self.port, timeout=3)
                if status == 200:
                    return
            except (urllib.error.URLError, OSError):
                time.sleep(0.2)
        raise SystemExit("控制面没有就绪（端口 %d）" % self.port)

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


class Harness:
    def __init__(self, *, worktree: Path, label: str, out: Path, ports: dict,
                 reuse_data: bool, backend_timeout: float, flow_script: Path) -> None:
        self.worktree = worktree
        self.label = label
        self.out = out
        self.ports = ports
        self.flow_script = flow_script
        self.reuse_data = reuse_data
        self.backend_timeout = backend_timeout
        self.log = Log(out / "run.log")
        self.temp = out / "temp"
        self.temp.mkdir(parents=True, exist_ok=True)
        self.screenshots = out / "screenshots"
        self.screenshots.mkdir(parents=True, exist_ok=True)
        self.data_dir = out / "data"
        self.pidfile = out / "pids.json"
        self.python = find_python(worktree)
        self.node = find_node()
        self.state: dict = {"label": label, "worktree": str(worktree),
                            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self.procs: dict[str, subprocess.Popen | None] = {
            "provider": None, "backend": None, "vite": None,
        }
        self.control: ControlServer | None = None
        self.flow_result: dict | None = None
        self.node_version = run([self.node, "--version"]).stdout.strip()

    # -- process bookkeeping ----------------------------------------------
    def save_state(self) -> None:
        self.state["pids"] = {
            name: (proc.pid if proc is not None else None) for name, proc in self.procs.items()
        }
        self.pidfile.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def load_state(self) -> dict:
        if self.pidfile.exists():
            try:
                return json.loads(self.pidfile.read_text(encoding="utf-8"))
            except ValueError:
                return {}
        return {}

    def kill_recorded(self) -> None:
        """只杀本次证据目录 pids.json 记录过的进程（以及本进程直接持有的子进程）。"""
        state = self.load_state()
        for pid in (state.get("pids") or {}).values():
            kill_tree(pid)
        for proc in self.procs.values():
            if proc is not None:
                kill_tree(proc.pid)
                try:
                    proc.wait(timeout=15)
                except Exception:  # noqa: BLE001
                    pass
        for name in list(self.procs.keys()):
            self.procs[name] = None

    def kill_port_owner_if_ours(self, port: int) -> str | None:
        """停服务后仍占着本 run 端口的，只可能是本次启动的子进程残留：按端口找到并杀。

        用端口归属而不是扫描全部进程的命令行 —— 扫描命令行会把「命令里恰好带着同样的
        脚本名/路径」的父进程（包括本驱动自己、甚至外层任务运行器）一起误杀。
        """
        if os.name != "nt" or not port_open(port):
            return None
        query = (
            "Get-NetTCPConnection -LocalPort %d -State Listen -ErrorAction SilentlyContinue | "
            "ForEach-Object { $p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $_.OwningProcess); "
            "$_.OwningProcess.ToString() + '|' + $p.Name + '|' + $p.CommandLine }" % port
        )
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", query],
                              capture_output=True, text=True, timeout=60)
        lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
        for line in lines:
            parts = line.split("|", 2)
            if len(parts) < 3:
                continue
            pid_text, name, command = parts
            try:
                pid = int(pid_text)
            except ValueError:
                continue
            lowered = (name or "").lower()
            signature = (command or "").lower()
            ours = lowered in ("python.exe", "node.exe", "msedge.exe") and (
                "fake_provider.py" in signature or "uvicorn" in signature
                or "vite.js" in signature or "remote-debugging-port=" in signature
            )
            if not ours:
                continue
            kill_tree(pid)
            return "killed pid=%d name=%s cmd=%s" % (pid, name, command[:160])
        return "owner not recognised: " + "; ".join(lines)[:300]

    def clean_ports(self) -> None:
        """先清自己上一轮记录的进程；被其它进程占用时如实报错，绝不强杀。"""
        self.kill_recorded()
        time.sleep(1.0)
        busy = []
        for name, port in self.ports.items():
            if port_open(port):
                busy.append((name, port))
        if busy:
            details = ["%s 端口 %d：%s" % (name, port, port_owner(port)) for name, port in busy]
            raise SystemExit("端口被其它进程占用（可能是别的智能体在跑），拒绝强杀：\n" + "\n".join(details))
        self.log("ports free: " + ", ".join("%s=%d" % (k, v) for k, v in self.ports.items()))

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        self.clean_ports()
        if not self.reuse_data and self.data_dir.exists():
            shutil.rmtree(self.data_dir, ignore_errors=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state.update({"dataDir": str(self.data_dir), "tempDir": str(self.temp),
                           "ports": self.ports, "python": self.python, "node": self.node,
                           "nodeVersion": self.node_version})
        self.save_state()
        env = clean_env(os.environ, self.temp)

        self.log.step("1. 本地假厂商（OpenAI 兼容；不是真实厂商）端口 %d" % self.ports["provider"])
        provider_log = (self.out / "provider.log").open("w", encoding="utf-8")
        self.procs["provider"] = subprocess.Popen(
            [self.python, str(FAKE_PROVIDER), "--port", str(self.ports["provider"])],
            cwd=str(E2E_ROOT), stdout=provider_log, stderr=subprocess.STDOUT, env=env,
        )
        self.save_state()
        if not wait_http("http://127.0.0.1:%d/__health" % self.ports["provider"], 40):
            raise SystemExit("假厂商没有就绪，见 " + str(self.out / "provider.log"))
        self.log("provider_ready pid=%d" % self.procs["provider"].pid)

        self.log.step("2. 真实后端（隔离数据域）+ 真实前端（vite dev）")
        backend_env = dict(env)
        backend_env.update({
            "PYTHONPATH": str(self.worktree / "backend" / "src"),
            "QIO_DATA_DIR": str(self.data_dir),
            "QIO_PORT": str(self.ports["backend"]),
            "QIO_DEV_INSECURE": "1",
            "QIO_ENABLE_TEST_EVENTS": "1",
        })
        backend_log = (self.out / "backend.log").open("w", encoding="utf-8")
        self.procs["backend"] = subprocess.Popen(
            [self.python, "-m", "uvicorn", "agent.main:create_app", "--factory",
             "--host", "127.0.0.1", "--port", str(self.ports["backend"]), "--log-level", "info"],
            cwd=str(self.worktree / "backend"), env=backend_env,
            stdout=backend_log, stderr=subprocess.STDOUT,
        )
        vite_env = dict(env)
        vite_env["VITE_QIO_BACKEND_URL"] = "http://127.0.0.1:%d" % self.ports["backend"]
        vite_log = (self.out / "vite.log").open("w", encoding="utf-8")
        self.procs["vite"] = subprocess.Popen(
            [self.node, "node_modules/vite/bin/vite.js",
             "--port", str(self.ports["vite"]), "--strictPort", "--host", "127.0.0.1"],
            cwd=str(self.worktree / "frontend"), env=vite_env,
            stdout=vite_log, stderr=subprocess.STDOUT,
        )
        self.save_state()
        started = time.monotonic()
        if not wait_http("http://127.0.0.1:%d/api/health" % self.ports["backend"],
                         self.backend_timeout):
            self.log("后端 %.0f 秒内没有就绪，最后 30 行：" % self.backend_timeout)
            self.log((self.out / "backend.log").read_text(encoding="utf-8", errors="replace")[-4000:])
            raise SystemExit("后端没有就绪")
        self.log("backend_ready %.1fs" % (time.monotonic() - started))
        if not wait_http("http://127.0.0.1:%d/" % self.ports["vite"], 180):
            raise SystemExit("vite 没有就绪，见 " + str(self.out / "vite.log"))
        self.log("vite_ready")

        self.log.step("3. 凭据（指向假厂商）+ onboarding")
        self.setup_credential()
        self.log.step("4. 测试控制面（故障注入 + 只读数据库事实）端口 %d" % self.ports["control"])
        self.control = ControlServer(self.data_dir / "app.db", self.ports["control"], self.log)
        self.control.start()

    def setup_credential(self) -> None:
        base = "http://127.0.0.1:%d" % self.ports["backend"]
        status, creds = http_json(base + "/api/credentials")
        items = (creds or {}).get("credentials") or []
        if items:
            self.state["credentialKeyId"] = items[0].get("key_id")
            self.log("credential already present: %s" % self.state["credentialKeyId"])
        else:
            payload = {
                "provider": "custom",
                "endpoint": "http://127.0.0.1:%d/v1" % self.ports["provider"],
                "secret": "sk-qio038-e2e-fake-0001",
                "default_model": "fake-model",
                "tags": ["main-loop"],
            }
            status, created = http_json(base + "/api/credentials", method="POST", body=payload, timeout=180)
            self.log("credential create status=%s key_id=%s verify=%s" % (
                status, (created or {}).get("key_id"),
                ((created or {}).get("verify") or {}).get("ok")))
            self.state["credentialKeyId"] = (created or {}).get("key_id")
        key_id = self.state.get("credentialKeyId")
        if key_id:
            try:
                status, payload = http_json(
                    base + "/api/models/default", method="POST",
                    body={"credential_id": key_id, "model_id": "fake-model"}, timeout=60,
                )
                resolved = ((payload or {}).get("main_chat") or {}).get("resolved") or {}
                self.log("default model status=%s usable=%s" % (status, resolved.get("usable")))
            except Exception as exc:  # noqa: BLE001
                self.log("default model failed: %s" % exc)
        for path, body in (
            ("/api/onboarding/seen", None),
            ("/api/onboarding/complete", None),
            ("/api/onboarding/hint", {"dismissed": True}),
        ):
            try:
                http_json(base + path, method="POST", body=body)
            except Exception as exc:  # noqa: BLE001
                self.log("onboarding %s failed: %s" % (path, exc))
        self.save_state()

    def run_flow(self) -> dict:
        self.log.step("5. 真实前端操作流程（Edge CDP，headless）: %s" % self.flow_script.name)
        env = clean_env(os.environ, self.temp)
        env.update({
            "E2E_LABEL": self.label,
            "E2E_WORKTREE": str(self.worktree),
            "E2E_OUT": str(self.out),
            "E2E_BASE": "http://127.0.0.1:%d" % self.ports["vite"],
            "E2E_API": "http://127.0.0.1:%d" % self.ports["backend"],
            "E2E_PROVIDER": "http://127.0.0.1:%d" % self.ports["provider"],
            "E2E_CONTROL": "http://127.0.0.1:%d" % self.ports["control"],
            "E2E_DATA": str(self.data_dir),
            "E2E_EDGE_PORT": str(self.ports["edge"]),
        })
        proc = run([self.node, str(self.flow_script)], cwd=E2E_ROOT, env=env, timeout=1500)
        self.log((proc.stdout or "").strip())
        if proc.stderr.strip():
            self.log("flow stderr:\n" + proc.stderr.strip())
        result_path = self.out / "flow-result.json"
        if result_path.exists():
            self.flow_result = json.loads(result_path.read_text(encoding="utf-8"))
        else:
            self.flow_result = {
                "ok": False, "fatal": "flow-result.json 不存在",
                "stdout": proc.stdout, "stderr": proc.stderr,
            }
        self.state["flowExit"] = proc.returncode
        self.save_state()
        return self.flow_result

    # -- evidence ----------------------------------------------------------
    def db_facts(self) -> dict:
        facts = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
        db = self.data_dir / "app.db"
        if not db.exists():
            return {"error": "app.db 不存在"}
        try:
            conn = sqlite3.connect(str(db), timeout=10)
            conn.row_factory = sqlite3.Row
            tables = {}
            for table in ("question_groups", "turn_journal", "messages",
                          "board_submissions", "board_intents"):
                try:
                    count = conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                    tables[table] = count
                except sqlite3.Error as exc:
                    tables[table] = "ERR: %s" % exc
            facts["counts"] = tables
            try:
                groups = [dict(row) for row in conn.execute(
                    "SELECT id AS group_id, state, delivery, continuation_state, "
                    "continuation_turn_id, answer_request_id, answers, board_id, submission_id "
                    "FROM question_groups ORDER BY rowid"
                ).fetchall()]
            except sqlite3.Error:
                groups = []
            facts["question_groups"] = groups
            try:
                turns = [dict(row) for row in conn.execute(
                    "SELECT turn_id, substr(message, 1, 100) AS message_head, status, reason, "
                    "actions, created_at FROM turn_journal ORDER BY rowid"
                ).fetchall()]
            except sqlite3.Error:
                turns = []
            facts["turn_journal"] = turns
            conn.close()
        except Exception as exc:  # noqa: BLE001
            facts["error"] = "%s: %s" % (type(exc).__name__, exc)
        return facts

    def archive(self) -> dict:
        self.log.step("6. 归档证据")
        provider_log = []
        try:
            status, payload = http_json("http://127.0.0.1:%d/__log" % self.ports["provider"])
            provider_log = (payload or {}).get("requests") or []
        except Exception as exc:  # noqa: BLE001
            self.log("provider log 读取失败: %s" % exc)
        (self.out / "provider-log.json").write_text(
            json.dumps({"requests": provider_log}, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log("provider requests=%d" % len(provider_log))
        db_facts = self.db_facts()
        (self.out / "db-facts.json").write_text(
            json.dumps(db_facts, ensure_ascii=False, indent=2), encoding="utf-8")
        control_actions = self.control.actions if self.control is not None else []
        (self.out / "control-actions.json").write_text(
            json.dumps(control_actions, ensure_ascii=False, indent=2), encoding="utf-8")
        summary = {
            "label": self.label,
            "worktree": str(self.worktree),
            "worktreeHead": self.git_head(),
            "dataDir": str(self.data_dir),
            "tempDir": str(self.temp),
            "ports": self.ports,
            "python": self.python,
            "node": self.node,
            "nodeVersion": self.node_version,
            "startedAt": self.state.get("startedAt"),
            "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "controlActions": control_actions,
            "providerRequestCount": len(provider_log),
            "flow": self.flow_result,
            "disclaimer": "本机假厂商（本地 OpenAI 兼容端点）+ 真实后端/真实前端/Edge CDP；"
                          "不是真实模型、真实厂商或联网验证；不联网、不使用真实 API Key、"
                          "不写真实用户数据目录。",
        }
        (self.out / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log("summary -> %s" % (self.out / "summary.json"))
        return summary

    def git_head(self) -> str:
        try:
            return (run(["git", "rev-parse", "HEAD"], cwd=self.worktree, timeout=30).stdout or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def stop(self) -> None:
        self.log.step("7. 清理（只清本次运行的进程）")
        if self.control is not None:
            self.control.stop()
            self.control = None
        self.kill_recorded()
        time.sleep(1.0)
        for port in self.ports.values():
            outcome = self.kill_port_owner_if_ours(port)
            if outcome:
                self.log("[cleanup] port %d: %s" % (port, outcome))
        time.sleep(0.5)
        busy = [port for port in self.ports.values() if port_open(port)]
        self.log("ports after teardown: %s" % ("all free" if not busy else "BUSY " + str(busy)))


def cmd_selftest() -> int:
    python = find_python(DEFAULT_WORKTREE)
    proc = run([python, str(FAKE_PROVIDER), "--selftest"], timeout=180)
    print(proc.stdout, proc.stderr)
    return proc.returncode


def cmd_report(out: Path) -> int:
    sys.path.insert(0, str(E2E_ROOT))
    from make_report import write_report  # noqa: PLC0415 - 只在 report 时需要

    return write_report(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="QIO 0.3.8 P2-3 真实应用 e2e（本机假厂商）")
    parser.add_argument("command", choices=["up", "flow", "down", "all", "selftest", "report"])
    parser.add_argument("--worktree", default=str(DEFAULT_WORKTREE))
    parser.add_argument("--label", default="S")
    parser.add_argument("--out", default="")
    parser.add_argument("--flow-script", default=str(FLOW_SCRIPT),
                        help="覆盖流程脚本（调试用；默认 flow.mjs）")
    parser.add_argument("--backend-timeout", type=float, default=300.0)
    parser.add_argument("--reuse-data", action="store_true",
                        help="复用证据目录里已有的数据域（调试迭代用；正式证据用全新数据域）")
    parser.add_argument("--provider-port", type=int, default=default_ports()["provider"])
    parser.add_argument("--backend-port", type=int, default=default_ports()["backend"])
    parser.add_argument("--vite-port", type=int, default=default_ports()["vite"])
    parser.add_argument("--edge-port", type=int, default=default_ports()["edge"])
    parser.add_argument("--control-port", type=int, default=default_ports()["control"])
    parser.add_argument("--keep", action="store_true", help="流程结束后不清理（调试用）")
    args = parser.parse_args()

    if args.command == "selftest":
        return cmd_selftest()
    if args.command == "report":
        out = Path(args.out) if args.out else Path.cwd()
        return cmd_report(out)

    ports = {
        "provider": args.provider_port,
        "backend": args.backend_port,
        "vite": args.vite_port,
        "edge": args.edge_port,
        "control": args.control_port,
    }
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if args.out:
        out = Path(args.out)
    else:
        temp_root = Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".")
        out = temp_root / "qio-e2e-p23" / ("%s-%s" % (args.label, stamp))
    out.mkdir(parents=True, exist_ok=True)
    harness = Harness(
        worktree=Path(args.worktree), label=args.label, out=out, ports=ports,
        reuse_data=args.reuse_data, backend_timeout=args.backend_timeout,
        flow_script=Path(args.flow_script),
    )
    harness.log("label=%s worktree=%s out=%s" % (args.label, args.worktree, out))
    try:
        if args.command in ("up", "all"):
            harness.start()
        if args.command in ("flow", "all"):
            result = harness.run_flow()
            harness.log("flow ok=%s fatal=%s" % (result.get("ok"), bool(result.get("fatal"))))
            harness.archive()
        if args.command == "down":
            harness.stop()
            return 0
        if args.command in ("all", "up") and not args.keep:
            harness.stop()
        elif args.command in ("all", "up") and args.keep:
            harness.log("services kept running: data=%s" % harness.data_dir)
        return 0
    except SystemExit as exc:
        harness.log("FAILED: %s" % exc)
        if args.command in ("all", "up") and not args.keep:
            try:
                harness.stop()
            except Exception:  # noqa: BLE001
                pass
        return 2
    except Exception as exc:  # noqa: BLE001
        harness.log("EXCEPTION: %r" % exc)
        if args.command in ("all", "up") and not args.keep:
            try:
                harness.stop()
            except Exception:  # noqa: BLE001
                pass
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
