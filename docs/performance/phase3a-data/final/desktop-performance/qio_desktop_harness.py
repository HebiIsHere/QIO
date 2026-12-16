# -*- coding: utf-8 -*-
"""Agent-B Windows Tauri Release desktop harness helpers."""
import os, sys, json, time, subprocess, socket, threading, urllib.request, urllib.error, datetime, shutil, signal
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AGENT_B = Path(r'D:/qio-dev/QIO_Phase3A_Final_Acceptance/Agent-B')
RAW = AGENT_B / 'raw'
DESKTOP = RAW / 'desktop'
PERF = RAW / 'performance'
SHOTS = RAW / 'screenshots'
NATIVE = {
    'B': DESKTOP / 'native-B' / 'qio-B.exe',
    'T': DESKTOP / 'native-T' / 'qio-T.exe',
}

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')

# ---------- local OpenAI-compatible fake provider (no external network, deterministic) ----------
class FakeProvider(BaseHTTPRequestHandler):
    conf = {'text': '这是一条桌面验收的本地合成回复：已收到消息，继续整理材料。', 'delay': 0.002}
    calls = []
    def log_message(self, *a): pass
    def _js(self, data, code=200):
        buf = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code); self.send_header('Content-Type', 'application/json; charset=utf-8'); self.send_header('Content-Length', str(len(buf))); self.end_headers(); self.wfile.write(buf)
    def do_GET(self):
        self._js({'object': 'list', 'data': [{'id': 'fake-model', 'object': 'model', 'owned_by': 'local'}]})
    def do_POST(self):
        try:
            n = int(self.headers.get('content-length', 0))
            body = json.loads(self.rfile.read(n) or b'{}') if n else {}
        except Exception:
            body = {}
        FakeProvider.calls.append({'t': time.time(), 'path': self.path, 'stream': bool(body.get('stream'))})
        text = FakeProvider.conf['text']
        if not body.get('stream'):
            return self._js({'id': 'chatcmpl-local', 'object': 'chat.completion', 'created': int(time.time()), 'model': 'fake-model', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': text}, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 10, 'completion_tokens': len(text)//2, 'total_tokens': 10+len(text)//2}})
        self.send_response(200); self.send_header('Content-Type', 'text/event-stream; charset=utf-8'); self.send_header('Cache-Control', 'no-cache'); self.end_headers()
        def emit(delta, finish=None):
            data = {'id': 'chatcmpl-local', 'object': 'chat.completion.chunk', 'created': int(time.time()), 'model': 'fake-model', 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
            self.wfile.write(('data: ' + json.dumps(data, ensure_ascii=False) + '\n\n').encode('utf-8')); self.wfile.flush()
        try:
            emit({'role': 'assistant'})
            for i in range(0, len(text), 24):
                emit({'content': text[i:i+24]}); time.sleep(FakeProvider.conf['delay'])
            emit({}, 'stop'); self.wfile.write(b'data: [DONE]\n\n'); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

def start_fake_provider(port=8734):
    srv = ThreadingHTTPServer(('127.0.0.1', port), FakeProvider)
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    return srv

# ---------- process helpers ----------
import psutil

def kill_tree(pid, timeout=5):
    try:
        root = psutil.Process(pid); procs = [root] + root.children(recursive=True)
    except psutil.NoSuchProcess:
        return {'killed': [], 'note': 'not-running'}
    for p in reversed(procs):
        try: p.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied): pass
    gone, alive = psutil.wait_procs(procs, timeout=timeout)
    for p in alive:
        try: p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied): pass
    if alive: psutil.wait_procs(alive, timeout=timeout)
    return [p.pid for p in procs]

def descendants(pid):
    try:
        root = psutil.Process(pid)
        return [root] + root.children(recursive=True)
    except psutil.NoSuchProcess:
        return []

# ---------- launch ----------
def make_env(data_dir, webview_dir, port):
    env = {k: v for k, v in os.environ.items() if not k.startswith('QIO_') and not k.lower().endswith('_proxy')}
    env['QIO_DATA_DIR'] = str(data_dir); env['QIO_WEBVIEW_DATA_DIR'] = str(webview_dir)
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = f'--remote-debugging-port={port} --remote-allow-origins=*'
    env['QIO_LOG'] = 'INFO'; env['NO_PROXY'] = '127.0.0.1,localhost'
    return env

def launch(exe, data_dir, webview_dir, port, workdir=None):
    exe = Path(exe); data_dir = Path(data_dir); webview_dir = Path(webview_dir)
    data_dir.mkdir(parents=True, exist_ok=True); webview_dir.mkdir(parents=True, exist_ok=True)
    logdir = data_dir / 'logs'; logdir.mkdir(exist_ok=True)
    env = make_env(data_dir, webview_dir, port)
    out = open(logdir / 'stdout.log', 'wb'); err = open(logdir / 'stderr.log', 'wb')
    flags = subprocess.CREATE_NEW_PROCESS_GROUP
    p = subprocess.Popen([str(exe)], cwd=str(workdir or exe.parent), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, creationflags=flags, close_fds=True)
    return p, {'pid': p.pid, 'exe': str(exe), 'dataDir': str(data_dir), 'webviewDir': str(webview_dir), 'port': port, 'launchedAt': now_iso()}

def wait_cdp(port, timeout=60, proc=None):
    deadline = time.time() + timeout; last = None
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f'Tauri process exited early code={proc.returncode}')
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/version', timeout=2) as f:
                return json.loads(f.read())
        except Exception as ex:
            last = str(ex)
        time.sleep(0.5)
    raise RuntimeError('CDP endpoint not ready: ' + str(last))

def connect_page(pw, port, timeout=30, retries=40):
    deadline = time.time() + timeout; last = None
    while time.time() < deadline:
        try:
            b = pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', timeout=5000)
            pages = [p for c in b.contexts for p in c.pages]
            if pages: return b, pages
        except Exception as ex:
            last = repr(ex)[:200]
        time.sleep(0.5)
    raise RuntimeError('CDP connect failed: ' + str(last))

# ---------- backend API via tauri invoke ----------
class BackendAPI:
    def __init__(self, page, timeout=30):
        deadline = time.time() + timeout; last = None
        while time.time() < deadline:
            try:
                info = page.evaluate("async()=>await window.__TAURI_INTERNALS__.invoke('qio_backend_info')")
                if info and info.get('port') and info.get('token'):
                    self.port = info['port']; self.token = info['token']; self.timeout = timeout
                    return
                last = 'empty backend info: ' + repr(info)[:200]
            except Exception as ex:
                last = repr(ex)[:300]
            time.sleep(0.5)
        raise RuntimeError('backend did not publish a session token: ' + str(last))
    def req(self, path, data=None, method=None):
        url = f'http://127.0.0.1:{self.port}{path}'
        headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.token}
        r = urllib.request.Request(url, data=None if data is None else json.dumps(data).encode('utf-8'), headers=headers, method=method or ('POST' if data is not None else 'GET'))
        try:
            with urllib.request.urlopen(r, timeout=self.timeout) as fh: return json.loads(fh.read() or b'{}')
        except urllib.error.HTTPError as ex:
            raise RuntimeError(f'HTTP {ex.code} {path}: {ex.read().decode("utf-8", "ignore")[:500]}')

if __name__ == '__main__':
    print('harness helper module; smoke in smoke_b.py')