#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QIO Phase 4A3 measurement runtime helpers (test tooling only; no production imports for the browser).

Provides an isolated real A1 backend (subprocess), a static server for the verified frozen production dist,
synthetic attachment uploads/board seeding via the real HTTP APIs, and lightweight Playwright helpers.
"""
from __future__ import annotations

import datetime, hashlib, http.server, json, os, re, socket, subprocess, sys, threading, time, traceback, urllib.error, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def now_iso(t=None):
    return datetime.datetime.fromtimestamp(t if t is not None else time.time()).astimezone().isoformat(timespec="milliseconds")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_identity(dist: Path) -> dict:
    dist = Path(dist)
    files = sorted(p for p in dist.rglob("*") if p.is_file())
    h = hashlib.sha256(); total = 0
    for p in files:
        rel = p.relative_to(dist).as_posix(); total += p.stat().st_size
        h.update(rel.encode("utf-8") + b"\x00" + sha256_file(p).encode("ascii") + b"\n")
    return {"distTreeSha256": h.hexdigest(), "distFileCount": len(files), "distBytes": total,
            "hashAlgorithm": "sha256(concat(relpath + NUL + sha256(file) + newline)) over sorted files"}


def tree_content_hashes(dist: Path) -> dict:
    dist = Path(dist)
    return {p.relative_to(dist).as_posix(): sha256_file(p) for p in sorted(dist.rglob("*")) if p.is_file()}


def write_json(path: Path, obj):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp.%d" % os.getpid())
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


class _Quiet(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".js": "application/javascript", ".mjs": "application/javascript", ".css": "text/css", ".wasm": "application/wasm"}
    def log_message(self, *a): pass


class StaticServer:
    """Serves the exact frozen dist directories (source of truth) at ephemeral loopback ports."""
    def __init__(self, dist: Path):
        self.dist = Path(dist).resolve(); root = str(self.dist)
        class Handler(_Quiet):
            def __init__(self, *a, **kw): super().__init__(*a, directory=root, **kw)
            def do_GET(self):
                if self.path.startswith("/api/"): self.send_error(404, "not found in production static dist")
                else: super().do_GET()
            def do_PUT(self): self.send_error(404, "not found in production static dist")
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.srv.server_port
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True); self.thread.start()

    def stop(self):
        try: self.srv.shutdown(); self.srv.server_close()
        except Exception: pass


class _FakeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _js(self, obj, status=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8"); self.send_response(status); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self._js({"object": "list", "data": [{"id": "fake-model", "object": "model", "owned_by": "local"}]})
    def do_POST(self):
        try: n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except Exception: body = {}
        if not body.get("stream"):
            return self._js({"id": "chatcmpl-local", "object": "chat.completion", "created": int(time.time()), "model": body.get("model") or "fake-model", "choices": [{"index": 0, "message": {"role": "assistant", "content": "本地合成 fake provider 回复"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}})
        self.send_response(200); self.send_header("Content-Type", "text/event-stream; charset=utf-8"); self.end_headers()
        try:
            for i in range(0, 32, 16):
                ch = {"id": "chatcmpl-local", "object": "chat.completion.chunk", "created": int(time.time()), "model": body.get("model") or "fake-model", "choices": [{"index": 0, "delta": {"content": "fake"}, "finish_reason": None}]}
                self.wfile.write(("data: " + json.dumps(ch, ensure_ascii=False) + "\n\n").encode("utf-8")); self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n"); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass


def start_fake_provider():
    """Local synthetic model protocol stub. No real model or network is used. Never connected during measured opening paths (no turns)."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def port_free(port: int) -> bool:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port)); return True
    except OSError:
        return False
    finally:
        s.close()


def filtered_env(extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QIO_", "VITE_", "WEBVIEW2_")) and not k.lower().endswith("_proxy")}
    env.update(extra); return env


class ProbeBackend:
    """Real isolated uvicorn backend from A1 fixed source; data dir is a temp external dir."""
    def __init__(self, *, src: Path, python: str, data_dir: Path, out_dir: Path, port: int = 8734):
        self.src = Path(src).resolve(); self.python = python; self.data = Path(data_dir); self.out = Path(out_dir)
        self.port = int(port); self.proc = None
        self.log_path = self.out / "backend.log"; self.log_path.parent.mkdir(parents=True, exist_ok=True)
    @property
    def base(self): return "http://127.0.0.1:%d" % self.port
    def start(self):
        if self.proc is not None: raise RuntimeError("backend already running")
        if not port_free(self.port): raise RuntimeError("required loopback port %d is in use (not killing other processes)" % self.port)
        self.data.mkdir(parents=True, exist_ok=True)
        env = filtered_env({"QIO_DATA_DIR": str(self.data), "PYTHONPATH": str(self.src), "QIO_PORT": str(self.port), "QIO_LOG": "WARNING", "NO_PROXY": "127.0.0.1,localhost", "PYTHONIOENCODING": "utf-8", "QIO_DEV_INSECURE": "1", "QIO_ALLOWED_ORIGINS": "http://127.0.0.1,http://localhost"})
        log = open(self.log_path, "ab"); self._logf = log
        p = subprocess.Popen([self.python, "-m", "uvicorn", "agent.main:create_app", "--factory", "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning"], cwd=str(self.src), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        self.proc = p
        deadline = time.time() + 75
        while time.time() < deadline:
            if p.poll() is not None:
                tail = self.log_path.read_text(encoding="utf-8", errors="ignore")[-2000:]
                raise RuntimeError("backend exited %s; log tail: %s" % (p.returncode, tail))
            try:
                r = self.req("/api/health", timeout=3)
                if isinstance(r, dict): return self
            except Exception: time.sleep(0.25)
        raise RuntimeError("backend health timeout port %s" % self.port)
    def stop(self):
        if self.proc is None: return
        try:
            import psutil
            p = psutil.Process(self.proc.pid); kids = p.children(recursive=True)
            for x in [p] + kids:
                try: x.terminate()
                except Exception: pass
            psutil.wait_procs([p] + kids, timeout=5)
            for x in [p] + kids:
                try: x.kill()
                except Exception: pass
            try: self.proc.wait(timeout=5)
            except Exception: pass
        except Exception:
            try: self.proc.kill(); self.proc.wait(timeout=5)
            except Exception: pass
        try: self._logf.close()
        except Exception: pass
        self.proc = None
    def req(self, path, data=None, method=None, raw=None, timeout=60, extra_headers=None):
        h = {}
        if extra_headers: h.update(extra_headers)
        payload = None
        if raw is not None: payload = raw
        elif data is not None: h["Content-Type"] = "application/json"; payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, headers=h, data=payload, method=method or ("POST" if payload is not None else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                b = r.read() or b"{}"; return json.loads(b)
        except urllib.error.HTTPError as ex:
            body = ex.read().decode("utf-8", "ignore")[:900]; raise RuntimeError("HTTP %s %s %s: %s" % (ex.code, ex.reason, path, body))
    def seed(self, fake_port: int):
        """Minimal isolated onboarding + local fake provider via real APIs. No real credentials/network."""
        out = {}
        try: cr = self.req("/api/credentials")
        except Exception as ex: cr = {}; out["credReadError"] = str(ex)[:160]
        if not cr.get("credentials"):
            self.req("/api/credentials", {"provider": "custom", "kind": "openai", "endpoint": "http://127.0.0.1:%d/v1" % fake_port, "secret": "sk-qio-synthetic-fake-local-provider", "default_model": "fake-model", "tags": ["main-loop"]}, method="POST")
            out["credentialsSeeded"] = True
        st = self.req("/api/onboarding/status")
        if not st.get("seen") and not st.get("wizard_seen"):
            try: self.req("/api/onboarding/seen", {}); out["onboardingSeen"] = True
            except Exception as ex: out["seenError"] = str(ex)[:160]
        if not st.get("done"):
            try: self.req("/api/onboarding/complete", {}); out["onboardingComplete"] = True
            except Exception as ex: out["completeError"] = str(ex)[:160]
        try: self.req("/api/onboarding/hint", {"dismissed": True}); out["hintDismissed"] = True
        except Exception as ex: out["hintError"] = str(ex)[:160]
        try:
            cur = self.req("/api/security/mode"); out["securityMode"] = cur.get("mode") if isinstance(cur, dict) else cur
        except Exception as ex: out["modeError"] = str(ex)[:160]
        return out
    def upload_all(self, manifest, fixtures_dir: Path, out_path: Path | None = None):
        up = {}
        for it in manifest["images"]:
            raw = (Path(fixtures_dir) / it["file"]).read_bytes()
            headers = {"X-QIO-Name": urllib.parse.quote(it["file"]), "X-QIO-Source-Kind": "browser_upload", "X-QIO-User-Note": urllib.parse.quote("phase4a3 synthetic fixture"), "Content-Type": "application/octet-stream"}
            req = urllib.request.Request(self.base + "/api/attachments/upload", data=raw, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=120) as r: res = json.loads(r.read())
            att = res.get("attachment") or res; aid = att.get("id") or att.get("attachment_id")
            if not aid: raise RuntimeError("no attachment id: " + json.dumps(res)[:300])
            up[it["key"]] = {"attachmentId": aid, "name": it["file"], "bytes": it["bytes"], "sha256": it["sha256"], "width": it["width"], "height": it["height"], "state": att.get("state")}
            if out_path: write_json(out_path, {"created": up})
        return up
    def current_topic(self):
        return str(self.req("/api/session/context").get("topic_id") or "")
    def bind_topic_board(self, topic_id: str):
        r = self.req("/api/interactive/topics/%s/board" % urllib.parse.quote(topic_id))
        return str(r.get("boardId") or ""), r
    def get_state(self, bid: str):
        return self.req("/api/interactive/boards/%s/state" % urllib.parse.quote(bid))
    def put_state(self, bid: str, cards, topic_id: str, reason: str, seq: int | None = None, extra_state: dict | None = None):
        if seq is None: seq = int((self.get_state(bid).get("state") or {}).get("seq") or 0)
        state = {"boardId": bid, "seq": int(seq), "updatedAt": "2026-12-20T00:00:00.000Z", "cards": cards, "groups": [], "links": [], "selection": [], "participationVersion": 1}
        if extra_state: state.update(extra_state)
        return self.req("/api/interactive/boards/%s/state" % urllib.parse.quote(bid), {"state": state, "reason": reason, "topicId": topic_id}, method="PUT")


def board_cards_count(state_response) -> dict:
    s = (state_response.get("state") or {})
    cards = s.get("cards") or []
    def kind(c): return c.get("kind")
    return {"seq": s.get("seq"), "total": len(cards), "text": sum(1 for c in cards if kind(c) == "text"), "file": sum(1 for c in cards if kind(c) == "file"), "groups": len(s.get("groups") or []), "links": len(s.get("links") or [])}
