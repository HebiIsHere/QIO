"""QIO Phase 3A final acceptance - isolated browser test environment for Agent A.

Real production frontend (historical verified dist-T served over HTTP), real Python
backend from the final worktree (temp QIO_DATA_DIR / SQLite), local fake OpenAI
provider on 127.0.0.1:8734.  No user database, no installed QIO, no network.
"""
from __future__ import annotations
import contextlib, functools, json, os, socket, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path("D:/qio-dev/worktrees/qio-p3a-final")
BACKEND_PY = Path("D:/qio-dev/qio/backend/.venv/Scripts/python.exe")
DIST = Path("D:/qio-dev/QIO_Phase3A_Closeout/raw/build/dist-T")
CHROME = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")
API = "http://127.0.0.1:8734"
BASE = "http://127.0.0.1:1420/"
ACCEPT = Path("D:/qio-dev/QIO_Phase3A_Final_Acceptance")

conf = {"tag": "验收", "style": "text", "n": 800, "delay": 0.004}
calls = []

# MemoryKeyring: keep the synthetic credential in process memory, never the OS keyring.
SERVER_CODE = r'''
from agent.credentials import store
kr = store.MemoryKeyring()
store._default_keyring = lambda: kr
from agent.main import create_app
import uvicorn
uvicorn.run(create_app(), host='127.0.0.1', port=8734, log_level='warning', access_log=False)
'''

def _now():
    return time.time()

class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def js(self, data):
        buf = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(buf))); self.end_headers(); self.wfile.write(buf)
    def do_GET(self):
        self.js({"object": "list", "data": [{"id": "fake-model", "object": "model", "owned_by": "local"}]})
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}"
        b = json.loads(raw)
        c = dict(conf)
        role = "other"
        blob = json.dumps(b.get("messages", []), ensure_ascii=False)
        if "用户要求解析器" in blob or "r9g-req-resolution" in blob:
            role = "requirement"
            text = json.dumps({"relation": "new", "target_requirement_id": None, "corrections": [], "limits": [], "reason": "假厂商：把这条消息当作新要求"}, ensure_ascii=False)
        elif b.get("stream") or (c["tag"] in blob and b.get("tools")):
            role = "main"
            # pure ASCII deterministic reply; avoids special-token injection in SSE framing
            text = ("Reply " + c["tag"] + " " + ("fixed synthetic paragraph for endurance probe. " * 200))[: max(20, int(c.get("n", 800)))]
        else:
            text = "ok"
        row = {"t": round(time.time() * 1000, 1), "role": role, "stream": bool(b.get("stream")), "tools": len(b.get("tools", [])), "size": len(text)}
        calls.append(row)
        if not b.get("stream"):
            return self.js({"id": "chatcmpl-local", "object": "chat.completion", "created": int(time.time()), "model": "fake-model", "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-cache"); self.end_headers()
        def emit(delta, finish=None):
            data = {"id": "chatcmpl-local", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake-model", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            self.wfile.write(("data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode()); self.wfile.flush()
        try:
            emit({"role": "assistant"}); row["first"] = round(time.time() * 1000, 1)
            step = 48
            for i in range(0, len(text), step):
                emit({"content": text[i:i + step]}); time.sleep(float(c.get("delay", 0.004)))
            emit({}, "stop"); self.wfile.write(b"data: [DONE]\n\n"); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            row["closed"] = True
        row["end"] = round(time.time() * 1000, 1)


class Static(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "application/javascript", ".mjs": "application/javascript"}
    def log_message(self, *args):
        pass


class Env:
    def __init__(self):
        self.tempdir = None
        self.proc = None
        self.stderr_file = None
        self._stack = contextlib.ExitStack()
        self.t_api = []
        self.t_started = None

    def request(self, path, data=None, method=None, timeout=30):
        req = urllib.request.Request(API + path, data=None if data is None else json.dumps(data).encode(), headers={"Content-Type": "application/json"}, method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as ex:
            body = ex.read().decode("utf8", "ignore")[:1200]
            raise RuntimeError("HTTP %s %s %s: %s" % (ex.code, method or ("POST" if data is not None else "GET"), path, body))

    def running(self):
        return self.proc is not None and self.proc.poll() is None


@contextmanager
def servers(log_dir=None):
    """Context manager: isolated fake provider + static dist-T + real QIO backend temp data."""
    env = Env()
    with contextlib.ExitStack() as stack:
        tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="qio-p3a-final-a-"))
        env.tempdir = tmp
        fake = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        static = None
        try:
            static = ThreadingHTTPServer(("127.0.0.1", 1420), functools.partial(Static, directory=str(DIST.resolve())))
        except OSError as ex:
            fake.server_close(); raise RuntimeError("static port 1420 busy: %r" % ex)
        for server in (fake, static):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(lambda: [s.shutdown() for s in (fake, static) if s is not None])
        envvars = {k: v for k, v in os.environ.items() if not k.startswith("QIO_") and not k.lower().endswith("_proxy")}
        envvars.update(PYTHONPATH=str(REPO / "backend/src"), QIO_DATA_DIR=tmp, QIO_DEV_INSECURE="1", QIO_PORT="8734", NO_PROXY="127.0.0.1,localhost", PYTHONIOENCODING="utf-8")
        env.t_started = time.time()
        env.stderr_file = open(str((Path(log_dir) if log_dir else Path(tempfile.gettempdir())) / "backend-stderr.log"), "a", encoding="utf8")
        env.proc = subprocess.Popen([str(BACKEND_PY), "-c", SERVER_CODE], env=envvars, cwd=str(REPO / "backend"), stdout=subprocess.DEVNULL, stderr=env.stderr_file)
        stack.callback(lambda: _stop_proc(env.proc))
        started = False
        for _ in range(900):
            if env.proc.poll() is not None:
                raise RuntimeError("backend exited code %s" % env.proc.returncode)
            try:
                env.request("/api/credentials")
                started = True; break
            except Exception:
                time.sleep(0.1)
        if not started:
            raise RuntimeError("backend did not become ready")
        created = env.request("/api/credentials", {"provider": "custom", "endpoint": "http://127.0.0.1:%d/v1" % fake.server_port, "secret": "sk-qio-synthetic-local-only", "default_model": "fake-model", "tags": ["main-loop"]})
        key_id = created.get("key_id") or created.get("id") or (created.get("credential") or {}).get("id")
        if not key_id:
            raise RuntimeError("credential create response lacks key id: %r" % (list(created.keys())[:20],))
        env.request("/api/models/default", {"credential_id": key_id, "model_id": "fake-model"})
        for path, body in (("seen", {}), ("complete", {}), ("hint", {"dismissed": True})):
            try:
                env.request("/api/onboarding/" + path, body)
            except Exception:
                pass
        yield env


@contextmanager
def frontend_only():
    """Static dist-T only, no backend/proxy; for UI-only inspection when another Agent holds 8734."""
    static = ThreadingHTTPServer(("127.0.0.1", 1420), functools.partial(Static, directory=str(DIST.resolve())))
    threading.Thread(target=static.serve_forever, daemon=True).start()
    try:
        yield (None, static)
    finally:
        static.shutdown(); static.server_close()


def _stop_proc(proc):

    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(8)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
    except Exception:
        pass


def env_test():
    with servers() as env:
        print("ready", env.proc.pid, env.tempdir)
        print(env.request("/api/credentials"))


if __name__ == "__main__":
    env_test()