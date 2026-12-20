# -*- coding: utf-8 -*-
"""Phase 4A2 probe runtime helpers (test-only; no QIO imports, no production changes).

Provides: StaticServer (serves a production dist tree), ProbeBackend (isolated real uvicorn from a logical
backend src with temp data dir/cache/DB + optional runtime-only hook), FakeProvider (loopback synthetic
local model endpoint for onboarding only; never called for image rendering), Playwright network observer +
summarizer, system load sampler, real HTTP warm-up helpers. All heavy work is invoked by phase4a2_probe.py.
"""
from __future__ import annotations
import datetime, hashlib, http.server, json, os, re, shutil, socket, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
HERE = Path(__file__).resolve().parent

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")
def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()
def write_json(path, obj):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp.%d" % os.getpid()); tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8"); os.replace(tmp, path)

class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".js": "application/javascript", ".mjs": "application/javascript", ".css": "text/css", ".wasm": "application/wasm"}
    def log_message(self, *a): pass

class StaticServer:
    """Serves an exact production dist directory on an ephemeral loopback port (reads files as-is)."""
    def __init__(self, dist: Path):
        self.dist = Path(dist).resolve(); root = str(self.dist)
        class Handler(_QuietHandler):
            def __init__(self, *a, **kw): super().__init__(*a, directory=root, **kw)
            def do_GET(self):
                if self.path.startswith("/api/"): self.send_error(404, "not found in production static dist")
                else: super().do_GET()
            def do_PUT(self): self.send_error(404, "not found in production static dist")
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler); self.url = "http://127.0.0.1:%d" % self.srv.server_port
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
                ch = {"id": "chatcmpl-local", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake-model", "choices": [{"index": 0, "delta": {"content": "fake"}, "finish_reason": None}]}
                self.wfile.write(("data: " + json.dumps(ch, ensure_ascii=False) + "\n\n").encode("utf-8")); self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n"); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass

def start_fake_provider():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeHandler); threading.Thread(target=srv.serve_forever, daemon=True).start(); return srv

def _filtered_env(extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QIO_", "VITE_", "WEBVIEW2_")) and not k.lower().endswith("_proxy")}
    env.update(extra); return env

class ProbeBackend:
    """Isolated real uvicorn backend for one version (B or T), with own temp data dir/SQLite/cache/port."""
    def __init__(self, role: str, *, src: Path, python: str, data_dir: Path, out: Path, hook_dir: Path | None, allowed_origins: str):
        self.role = role; self.src = Path(src).resolve(); self.python = python; self.data = Path(data_dir); self.out = Path(out)
        self.hook_dir = hook_dir; self.allowed_origins = allowed_origins; self.port = free_port()
        self.token = "p42-local-" + hashlib.sha256((role + "|" + str(self.data)).encode()).hexdigest()[:28]
        self.proc = None; self.log_path = self.out / "logs" / ("backend-%s.log" % role); self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.started_at = []; self.restarts = 0
    @property
    def base(self): return "http://127.0.0.1:%d" % self.port
    def start(self):
        if self.proc is not None: raise RuntimeError("backend already running")
        self.data.mkdir(parents=True, exist_ok=True)
        env = _filtered_env({"QIO_DATA_DIR": str(self.data), "PYTHONPATH": str(self.src), "QIO_PORT": str(self.port), "QIO_LOG": "WARNING", "NO_PROXY": "127.0.0.1,localhost", "PYTHONIOENCODING": "utf-8", "QIO_ALLOWED_ORIGINS": self.allowed_origins, "QIO_DEV_INSECURE": "1"})
        if self.hook_dir is not None:
            env["PYTHONPATH"] = str(self.src) + os.pathsep + str(self.hook_dir); env["QIO_P4A2_HOOK_DIR"] = str(self.out / "hook-stats"); env["QIO_P4A2_HOOK_ROLE"] = self.role
        log = open(self.log_path, "ab"); self._logf = log
        p = subprocess.Popen([self.python, "-m", "uvicorn", "agent.main:create_app", "--factory", "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning"], cwd=str(self.src), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.proc = p; self.started_at.append(now_iso()); self._logf = log
        deadline = time.time() + 75
        while time.time() < deadline:
            if p.poll() is not None: raise RuntimeError("isolated backend %s exited %s; see %s" % (self.role, p.returncode, self.log_path))
            try:
                r = self.req("/api/health", timeout=3)
                if isinstance(r, dict): return self
            except Exception: time.sleep(0.25)
        raise RuntimeError("isolated backend %s health timeout (port %s)" % (self.role, self.port))
    def stop(self):
        if self.proc is None: return
        try:
            import psutil
            p = psutil.Process(self.proc.pid); kids = p.children(recursive=True)
            for x in [p] + kids:
                try: x.terminate()
                except Exception: pass
            psutil.wait_procs([p] + kids, timeout=4)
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
    def restart(self):
        """Restart on the SAME port so the already-open browser observer (port-bound) keeps working; clears in-process cache/scheduler state."""
        port = self.port; self.stop(); self.restarts += 1
        for _ in range(60):
            s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port)); s.close(); break
            except OSError:
                s.close(); time.sleep(0.1)
        time.sleep(0.25)
        self.port = port; return self.start()
    def req(self, path, data=None, method=None, raw=None, timeout=60, token=True):
        h = {}
        if token: h["Authorization"] = "Bearer " + self.token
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
        try: cr = self.req("/api/credentials")
        except Exception as ex: cr = {}
        if not cr.get("credentials"):
            self.req("/api/credentials", {"provider": "custom", "kind": "openai", "endpoint": "http://127.0.0.1:%d/v1" % fake_port, "secret": "sk-qio-synthetic-fake-local-provider", "default_model": "fake-model", "tags": ["main-loop"]}, method="POST")
        st = self.req("/api/onboarding/status")
        if not st.get("seen") and not st.get("wizard_seen"):
            try: self.req("/api/onboarding/seen", {})
            except Exception: pass
        if not st.get("done"):
            try: self.req("/api/onboarding/complete", {})
            except Exception: pass
        try: self.req("/api/onboarding/hint", {"dismissed": True})
        except Exception: pass
        # Keep the default (restricted) permission mode: an unrestricted mode would let the A2 upload hook
        # prefetch tier-512 previews and pre-fill an "empty" derived cache before the first-paint sample.
        try:
            cur = self.req("/api/security/mode")
            return {"mode": cur.get("mode") if isinstance(cur, dict) else cur, "changed": False}
        except Exception as ex:
            return {"mode": "unknown", "error": str(ex)[:120]}
    def set_mode(self, mode="unrestricted"):
        return self.req("/api/security/mode", {"mode": mode, "user_confirmed": True}, method="PUT")
    def cache_dir(self): return self.data / "cache" / "image-previews"
    def process_rss(self):
        try:
            import psutil
            p = psutil.Process(self.proc.pid); procs = [p] + p.children(recursive=True); rss = 0; priv = 0
            for x in procs:
                try:
                    mi = x.memory_info(); rss += int(getattr(mi, "rss", 0) or 0); priv += int(getattr(mi, "private", 0) or 0)
                except Exception: pass
            return {"pids": len(procs), "rssBytes": rss, "privateBytes": priv, "note": "backend process tree sum (not exclusive)"}
        except Exception as ex: return {"error": str(ex)[:160]}

def serve_identity(dist_dir: Path):
    files = sorted(p for p in Path(dist_dir).rglob("*") if p.is_file()); h = hashlib.sha256(); total = 0
    for p in files:
        rel = p.relative_to(dist_dir).as_posix(); total += p.stat().st_size; h.update(rel.encode("utf-8") + b"\x00" + sha256_file(p).encode("ascii") + b"\n")
    return {"distTreeSha256": h.hexdigest(), "distFileCount": len(files), "distBytes": total, "hashAlgorithm": "sha256(concat(relpath + NUL + sha256(file) + newline)) sorted by relpath"}

def ensure_fixtures(fixtures_dir: Path, pil_py: str):
    fixtures_dir.mkdir(parents=True, exist_ok=True); manifest = fixtures_dir / "fixtures-manifest.json"
    if manifest.exists():
        try:
            m = json.loads(manifest.read_text(encoding="utf-8"))
            if all((fixtures_dir / it["file"]).exists() for it in m["items"]): return m
        except Exception: pass
    r = subprocess.run([pil_py, str(HERE / "phase4a2_fixtures.py"), "--out", str(fixtures_dir)], capture_output=True, text=True, timeout=600)
    if r.returncode != 0: raise RuntimeError("fixture generation failed: " + (r.stderr or r.stdout)[-1200:])
    return json.loads(manifest.read_text(encoding="utf-8"))

def item_path(fixtures_dir: Path, item: dict): return fixtures_dir / item["file"]

def upload_fixtures(backend: ProbeBackend, fixtures_dir: Path, manifest: dict, out: Path):
    cache_path = out / ("uploads-%s.json" % backend.role)
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            sig = {it["key"]: it["sha256"] for it in manifest["items"]}
            if cached.get("sig") == sig and cached.get("created"): return cached
        except Exception: pass
    created = {}; failed = {}
    for item in manifest["items"]:
        key = item["key"]; raw = item_path(fixtures_dir, item).read_bytes()
        headers = {"X-QIO-Name": urllib.parse.quote(item["file"]), "X-QIO-Source-Kind": "browser_upload", "X-QIO-User-Note": urllib.parse.quote("phase4a2 synthetic fixture"), "Content-Type": "application/octet-stream"}
        req = urllib.request.Request(backend.base + "/api/attachments/upload", data=raw, headers={"Authorization": "Bearer " + backend.token, **headers}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as r: res = json.loads(r.read())
            att = res.get("attachment") or res; aid = att.get("id") or att.get("attachment_id")
            if not aid: raise RuntimeError("no attachment id: " + json.dumps(res)[:200])
            created[key] = {"attachmentId": aid, "name": item["file"], "size": item["bytes"], "sha256": item["sha256"], "displayWidth": item["displayWidth"], "displayHeight": item["displayHeight"], "storedWidth": item["storedWidth"], "storedHeight": item["storedHeight"], "media": item["media"], "fixtureKind": item["fixtureKind"], "state": att.get("state")}
        except Exception as ex: failed[key] = str(ex)[:300]
        write_json(out / ("uploads-%s-progress.json" % backend.role), {"created": created, "failed": failed})
    if failed: raise RuntimeError("fixture upload failed (%s): %s" % (backend.role, json.dumps(failed)[:800]))
    doc = {"sig": {it["key"]: it["sha256"] for it in manifest["items"]}, "created": created, "failed": failed, "uploadedAt": now_iso()}; write_json(cache_path, doc); return doc

def attachment_get(backend: ProbeBackend, aid: str):
    try:
        r = backend.req("/api/attachments/%s" % aid); a = r.get("attachment") or r
        return {"id": a.get("id") or a.get("attachment_id"), "name": a.get("name") or a.get("filename"), "size": a.get("size_bytes") or a.get("size"), "state": a.get("state"), "kind": a.get("kind"), "sha256": a.get("sha256"), "availability": a.get("availability")}
    except Exception as ex: return {"error": str(ex)[:200]}

def http_image_preview(backend: ProbeBackend, aid: str, tier: int, timeout=30):
    """Real HTTP GET /image-preview?tier=T via urllib (used only for untimed cache warm-up / capability probe)."""
    url = backend.base + "/api/attachments/%s/image-preview?tier=%d" % (aid, tier)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + backend.token}, method="GET")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            b = r.read(); hdr = {k.lower(): v for k, v in r.headers.items()}; status = r.status
        info = {"status": status, "ms": round((time.time() - t0) * 1000.0, 2), "bytes": len(b)}
        if status == 200:
            for k in ("x-qio-preview-tier", "x-qio-preview-width", "x-qio-preview-height", "x-qio-original-width", "x-qio-original-height", "x-qio-original-bytes", "x-qio-preview-recipe", "x-qio-content-version", "content-type"): info[k] = hdr.get(k, "")
        try:
            j = json.loads(b); info.update({"bodyStatus": j.get("status"), "reason": j.get("reason", "")})
        except Exception: pass
        return info
    except urllib.error.HTTPError as ex:
        body = ex.read().decode("utf-8", "ignore")[:240]; return {"status": ex.code, "ms": round((time.time() - t0) * 1000.0, 2), "error": body, "bytes": len(body)}
    except Exception as ex: return {"status": -1, "ms": round((time.time() - t0) * 1000.0, 2), "error": str(ex)[:200]}

def warm_previews(backend: ProbeBackend, pairs, *, out: Path, label: str, timeout_s=180.0, poll_s=0.15):
    """Warm T derived previews for a list of (key, tier) via real HTTP polling to 200. Not timed as a sample."""
    started = now_iso(); t0 = time.time(); results = []
    for key, tier in pairs:
        aid = None
        if isinstance(key, str) and key.startswith("att_"): aid = key
        elif isinstance(key, str):
            try: aid = backend.attach_map[key]
            except Exception: aid = None
        elif isinstance(key, dict): aid = key.get("attachmentId") or key.get("id")
        if not aid: results.append({"key": str(key), "tier": tier, "error": "missing attachment id"}); continue
        info = http_image_preview(backend, aid, tier); attempts = 1
        deadline = time.time() + timeout_s
        while isinstance(info.get("status"), int) and info.get("status") == 202 and info.get("bodyStatus") in ("pending", "deferred") and time.time() < deadline:
            time.sleep(poll_s); info = http_image_preview(backend, aid, tier); attempts += 1
        results.append({"key": key, "tier": tier, "attempts": attempts, **{k: info.get(k) for k in ("status", "bodyStatus", "reason", "ms", "bytes", "x-qio-preview-width", "x-qio-preview-height")}})
    doc = {"label": label, "version": backend.role, "startedAt": started, "wallMs": round((time.time() - t0) * 1000.0, 2), "results": results, "allReady": all(r.get("status") == 200 for r in results) if results else True}
    write_json(out / ("warm-%s.json" % label), doc); return doc

# --------------------------------------------------------------------------- network observer
def attach_network_observer(page, backend_port: int):
    log = {"events": [], "order": 0}
    def classify(req, path, q, status=None, range_header=""):
        is_att = path.startswith("/api/attachments/")
        if is_att and path.endswith("/content"):
            if q.get("verify") == ["1"]: return "verify"
            if (range_header or "").strip() or status == 206: return "rangeContent"
            return "content"
        if is_att and path.endswith("/image-preview"): return "imagePreview"
        if is_att and path.endswith("/preview"): return "legacyPreview"
        if is_att and re.match(r"^/api/attachments/[^/]+$", path): return "metadata"
        if is_att: return "attachmentOther"
        if path.startswith("/api/interactive/"): return "board"
        if path.startswith("/api/"): return "otherApi"
        return "staticOrOther"
    def on_request(req):
        try:
            u = urllib.parse.urlparse(req.url)
            if not (u.hostname in ("127.0.0.1", "localhost") and u.port == backend_port): return
            q = urllib.parse.parse_qs(u.query); log["order"] += 1
            kind = classify(req, u.path, q, None, req.headers.get("range", ""))
            log.setdefault("inflight", {})[req] = {"t": time.time(), "t0": time.perf_counter(), "order": log["order"], "method": req.method, "kind": kind, "path": u.path, "tier": (q.get("tier") or [None])[0], "resourceType": req.resource_type, "range": req.headers.get("range", ""), "queryKeys": sorted(q.keys())}
        except Exception: pass
    def on_response(resp):
        try:
            req = resp.request; u = urllib.parse.urlparse(resp.url)
            if not (u.hostname in ("127.0.0.1", "localhost") and u.port == backend_port): return
            info = log.get("inflight", {}).pop(req, None) or {"t": time.time(), "order": log["order"], "method": req.method, "kind": classify(req, u.path, {}, resp.status, req.headers.get("range", "")), "path": u.path, "tier": (urllib.parse.parse_qs(u.query).get("tier") or [None])[0]}
            hdrs = {}
            try: hdrs = {k.lower(): v for k, v in resp.headers.items()}
            except Exception: pass
            cl = hdrs.get("content-length"); bytes_ = int(cl) if (cl or "").isdigit() else None
            kind = info.get("kind") or classify(req, u.path, {}, resp.status, req.headers.get("range", ""))
            ev = {"seq": info.get("order"), "t": time.time(), "t0": info.get("t0"), "durationMs": round((time.perf_counter() - info["t0"]) * 1000.0, 2) if info.get("t0") else None, "method": req.method, "kind": kind, "path": u.path, "status": resp.status, "bytes": bytes_, "contentLengthHeader": cl, "tier": info.get("tier"), "range": info.get("range", ""), "resourceType": info.get("resourceType"), "cacheControl": hdrs.get("cache-control", ""), "xContentVersion": hdrs.get("x-qio-content-version", ""), "xPreviewTier": hdrs.get("x-qio-preview-tier", ""), "xPreviewWidth": hdrs.get("x-qio-preview-width", ""), "xPreviewHeight": hdrs.get("x-qio-preview-height", ""), "xPreviewRecipe": hdrs.get("x-qio-preview-recipe", ""), "xOriginalWidth": hdrs.get("x-qio-original-width", ""), "xOriginalHeight": hdrs.get("x-qio-original-height", ""), "xOriginalBytes": hdrs.get("x-qio-original-bytes", ""), "contentType": hdrs.get("content-type", ""), "failed": False}
            log["events"].append(ev)
        except Exception: pass
    def on_failed(req):
        try:
            u = urllib.parse.urlparse(req.url)
            if not (u.hostname in ("127.0.0.1", "localhost") and u.port == backend_port): return
            q = urllib.parse.parse_qs(u.query); info = log.get("inflight", {}).pop(req, None) or {"t": time.time(), "t0": None, "order": log["order"], "method": req.method, "kind": classify(req, u.path, q), "path": u.path, "tier": (q.get("tier") or [None])[0]}
            failure = ""
            try: failure = str(req.failure or "")
            except Exception: pass
            aborted = ("abort" in failure.lower() or "cancel" in failure.lower())
            log["events"].append({"seq": info.get("order"), "t": time.time(), "t0": info.get("t0"), "method": info.get("method"), "kind": info.get("kind") or classify(req, u.path, q), "path": u.path, "status": 0, "bytes": 0, "tier": info.get("tier"), "failed": True, "aborted": aborted, "error": failure[:180], "resourceType": info.get("resourceType")})
        except Exception: pass
    page.on("request", on_request); page.on("response", on_response); page.on("requestfailed", on_failed)
    return log

def events_since(log, t_start: float):
    return [e for e in log["events"] if e.get("t", 0) >= t_start]

def summarize_events(events):
    def ok(e): return not e.get("failed")
    def cls(e, k): return e.get("kind") == k
    content = [e for e in events if ok(e) and cls(e, "content") and e.get("status") == 200]
    contentOther = [e for e in events if ok(e) and cls(e, "content") and e.get("status") != 200]
    rangeC = [e for e in events if ok(e) and cls(e, "rangeContent") and e.get("status") in (200, 206)]
    verify = [e for e in events if ok(e) and cls(e, "verify")]
    prev = [e for e in events if ok(e) and cls(e, "imagePreview")]
    prev200 = [e for e in prev if e.get("status") == 200]
    prev202 = [e for e in prev if e.get("status") == 202]
    prevOther = [e for e in prev if e.get("status") not in (200, 202)]
    prev404 = [e for e in prevOther if e.get("status") == 404]
    legacy = [e for e in events if ok(e) and cls(e, "legacyPreview")]
    legacy200 = [e for e in legacy if e.get("status") == 200]
    metadata = [e for e in events if ok(e) and cls(e, "metadata")]
    board = [e for e in events if ok(e) and cls(e, "board")]
    boardWrites = [e for e in board if str(e.get("method") or "").upper() in ("PUT", "PATCH", "POST", "DELETE")]
    otherApi = [e for e in events if ok(e) and cls(e, "otherApi")]
    attachmentOther = [e for e in events if ok(e) and cls(e, "attachmentOther")]
    aborted = [e for e in events if e.get("failed") and e.get("aborted")]
    # B baseline has no /image-preview endpoint: its 404 is classified separately as previewEndpointUnsupported, NOT a failure.
    prevRealOther = [e for e in prevOther if e.get("status") != 404]
    sseReconnects = [e for e in events if e.get("failed") and not e.get("aborted") and str(e.get("path", "")).startswith("/api/events")]
    failed = [e for e in events if e.get("failed") and not e.get("aborted") and not str(e.get("path", "")).startswith("/api/events")] + [e for e in events if ok(e) and e.get("status", 0) >= 400 and e.get("kind") in ("content", "rangeContent", "verify", "legacyPreview", "metadata", "attachmentOther", "board")] + prevRealOther
    def sbytes(evs): return sum(int(e.get("bytes") or 0) for e in evs)
    by_tier = {}
    for e in prev:
        k = str(e.get("tier") or e.get("xPreviewTier") or "default"); d = by_tier.setdefault(k, {"read200": 0, "bytes200": 0, "pending202": 0, "other": 0})
        if e.get("status") == 200: d["read200"] += 1; d["bytes200"] += int(e.get("bytes") or 0)
        elif e.get("status") == 202: d["pending202"] += 1
        else: d["other"] += 1
    statusCounts = {}
    for e in prev: statusCounts[str(e.get("status"))] = statusCounts.get(str(e.get("status")), 0) + 1
    unique200 = sorted({(e.get("path", "").split("/")[-2], str(e.get("xPreviewTier") or e.get("tier") or "")) for e in prev200})
    total_image = sbytes(content) + sbytes(contentOther) + sbytes(rangeC) + sbytes(verify) + sbytes(prev) + sbytes(legacy) + sbytes(metadata) + sbytes(attachmentOther)
    return {
        "fullContentReads": len(content), "fullContentBytes": sbytes(content), "contentOtherReads": len(contentOther),
        "rangeContentReads": len(rangeC), "rangeContentBytes": sbytes(rangeC),
        "verifyReads": len(verify), "verifyBytes": sbytes(verify), "verifyStatuses": sorted({e.get("status") for e in verify}),
        "previewReads": len(prev200), "previewBytes": sbytes(prev200),
        "previewPending": len(prev202), "previewPendingStatuses": statusCounts, "previewOtherStatuses": sorted({e.get("status") for e in prevOther}),
        "previewEndpointUnsupported": len(prev404),
        "legacyPreviewReads": len(legacy200), "legacyPreviewBytes": sbytes(legacy200),
        "metadataReads": len(metadata), "metadataBytes": sbytes(metadata),
        "attachmentOtherReads": len(attachmentOther), "otherApiReads": len(otherApi),
        "totalImageTransferBytes": total_image,
        "cancelledRequests": len(aborted), "failedRequests": len(failed), "sseReconnects": len(sseReconnects),
        "previewByTier": by_tier,
        "preview200Pairs": [{"path": e.get("path"), "tier": e.get("xPreviewTier") or e.get("tier"), "bytes": e.get("bytes"), "previewWidth": e.get("xPreviewWidth"), "previewHeight": e.get("xPreviewHeight"), "originalWidth": e.get("xOriginalWidth"), "originalHeight": e.get("xOriginalHeight"), "originalBytes": e.get("xOriginalBytes"), "contentType": e.get("contentType"), "recipe": e.get("xPreviewRecipe")} for e in prev200],
        "verifyEvents": [{"path": e.get("path"), "status": e.get("status"), "bytes": e.get("bytes"), "ms": e.get("durationMs")} for e in verify],
        "contentEvents": [{"path": e.get("path"), "status": e.get("status"), "bytes": e.get("bytes"), "ms": e.get("durationMs"), "xContentVersion": e.get("xContentVersion")} for e in content],
        "boardWrites": len(boardWrites), "boardReads": len(board) - len(boardWrites),
        "eventsInWindow": len([e for e in events if e.get("kind") not in ("otherApi",)]),
        "abortedDetails": [{"path": e.get("path"), "kind": e.get("kind"), "error": e.get("error")} for e in aborted],
        "failedDetails": [{"path": e.get("path"), "kind": e.get("kind"), "status": e.get("status"), "error": e.get("error")} for e in failed],
    }

# --------------------------------------------------------------------------- system load sampler
class LoadSampler:
    """Samples whole-machine CPU% (psutil interval=None, primed) and available RAM every 0.4s during a sample."""
    def __init__(self, interval=0.4):
        import psutil
        self.psutil = psutil; self.interval = interval; self.samples = []; self._stop = threading.Event(); self._t = None
    def start(self):
        self.psutil.cpu_percent(interval=None); self.samples = []
        def run():
            while not self._stop.is_set():
                try:
                    vm = self.psutil.virtual_memory(); self.samples.append({"t": time.time(), "cpuPct": self.psutil.cpu_percent(interval=None), "availableBytes": int(vm.available), "usedPct": float(vm.percent)})
                except Exception: pass
                self._stop.wait(self.interval)
        self._t = threading.Thread(target=run, daemon=True); self._t.start(); return self
    def stop(self, cpu_max=70.0, avail_min=4 * 1024 * 1024 * 1024):
        self._stop.set()
        if self._t is not None: self._t.join(timeout=2.0)
        cpus = [s["cpuPct"] for s in self.samples if isinstance(s.get("cpuPct"), (int, float))]; avs = [s["availableBytes"] for s in self.samples]
        out = {"samples": len(self.samples), "cpuPctMax": max(cpus) if cpus else None, "cpuPctAvg": round(sum(cpus) / len(cpus), 2) if cpus else None, "availableBytesMin": min(avs) if avs else None, "availableGiBMin": round(min(avs) / (1024 ** 3), 2) if avs else None, "thresholds": {"cpuPctMax": cpu_max, "availableGiBMin": 4.0}}
        out["cpuOver70"] = bool(out["cpuPctMax"] is not None and out["cpuPctMax"] > cpu_max); out["memoryUnder4GiB"] = bool(out["availableBytesMin"] is not None and out["availableBytesMin"] < avail_min)
        return out

def preflight():
    import psutil
    vm = psutil.virtual_memory(); cpu = psutil.cpu_percent(interval=0.3)
    procs = []
    for p in psutil.process_iter(["name", "pid", "memory_info"]):
        try:
            mi = p.info.get("memory_info"); procs.append({"name": p.info["name"], "pid": p.info["pid"], "rssMB": round((mi.rss if mi else 0) / (1024 * 1024), 1)})
        except Exception: pass
    procs.sort(key=lambda x: -x["rssMB"])
    return {"t": now_iso(), "cpuPct": cpu, "availableGiB": round(vm.available / (1024 ** 3), 2), "totalGiB": round(vm.total / (1024 ** 3), 2), "topProcesses": procs[:10]}

def read_hook_stats(out: Path, role: str):
    p = out / "hook-stats" / ("stats.%s.json" % role)
    try: return json.loads(p.read_text(encoding="utf-8"))
    except Exception: return None

def hook_delta(before, after, t_start: float, t_end: float):
    """Summarize independent backend observations for a sample window [t_start, t_end] using hook event t0/t1."""
    if not after: return {"available": False, "note": "no hook stats (backend not instrumented or not yet written)"}
    before = before or {}
    def arr(d, k): return list((d or {}).get(k) or [])
    def inw(e, lo=None, hi=None): return (lo is None or e.get("t0", 0) >= lo - 0.002) and (hi is None or e.get("t0", 0) <= hi + 0.002)
    gen = [e for e in arr(after, "generateEvents") if inw(e, t_start, t_end)]
    probe = [e for e in arr(after, "probeEvents") if inw(e, t_start, t_end)]
    snaps = [e for e in arr(after, "snapshotEvents") if inw(e, t_start, t_end)]
    digs = [e for e in arr(after, "digestEvents") if inw(e, t_start, t_end)]
    gok = [e for e in gen if e.get("ok")]; gfail = [e for e in gen if not e.get("ok")]
    src_bytes = sum(int(e.get("bytes") or 0) for e in digs if e.get("ok") and e.get("captureBytes"))
    digest_bytes = sum(int(e.get("bytes") or 0) for e in digs if e.get("ok"))
    def snap_origin(o): return [e for e in snaps if e.get("origin") == o]
    cache_after = ((after.get("live") or {}).get("cache") or {}); sched_after = ((after.get("live") or {}).get("scheduler") or {})
    cache_before = ((before.get("live") or {}).get("cache") or {}); sched_before = ((before.get("live") or {}).get("scheduler") or {})
    def cdiff(k):
        a = cache_after.get(k); b = cache_before.get(k)
        return (int(a) - int(b)) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else None
    def sdiff(k):
        a = sched_after.get(k); b = sched_before.get(k)
        return (int(a) - int(b)) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else None
    samples = [s for s in arr(after, "samples") if s.get("t", 0) >= t_start - 0.05 and s.get("t", 0) <= t_end + 0.25]
    def peak(k):
        vals = [s.get(k) for s in samples if isinstance(s.get(k), (int, float))]
        return max(vals) if vals else None
    return {
        "available": True, "role": after.get("role"), "wrappedModules": after.get("wrapped"), "hookErrors": (after.get("errors") or [])[-6:],
        "previewGenerationEvents": [{"tier": e.get("tier"), "ok": e.get("ok"), "durationMs": e.get("durationMs"), "sourceBytes": e.get("sourceBytes"), "previewBytes": e.get("previewBytes"), "previewW": e.get("previewW"), "previewH": e.get("previewH"), "mediaType": e.get("mediaType"), "error": e.get("error"), "reason": e.get("reason"), "cancelled": e.get("cancelled"), "thread": e.get("thread")} for e in gen],
        "probeEvents": [{"ok": e.get("ok"), "bytes": e.get("bytes"), "error": e.get("error"), "reason": e.get("reason")} for e in probe],
        "previewGenerationCount": len(gok), "previewGenerationFailures": len(gfail), "previewGenerationTotalCalls": len(gen),
        "generationDurationMsTotal": round(sum(float(e.get("durationMs") or 0) for e in gen), 2), "generationDurationMsMax": max([float(e.get("durationMs") or 0) for e in gen], default=None), "generationDurationMsMin": min([float(e.get("durationMs") or 0) for e in gen], default=None),
        "peakConcurrentGenerations": (max([int(before.get("generateActive", 0) or 0)] + [int(s.get("generateActive", 0) or 0) for s in samples]) if samples else before.get("generateActive")),
        "peakConcurrentGenerationsFromProcess": after.get("generatePeak"),
        "generationPreviewBytesTotal": sum(int(e.get("previewBytes") or 0) for e in gok),
        "sourceReadBytes": src_bytes, "digestReadBytes": digest_bytes,
        "digestCalls": len(digs), "digestCallsCaptureBytesTrue": len([e for e in digs if e.get("captureBytes")]), "digestCallsVerifyOnly": len([e for e in digs if e.get("ok") and not e.get("captureBytes")]), "digestFailures": len([e for e in digs if not e.get("ok")]),
        "snapshotCalls": len(snaps), "snapshotByOrigin": {o: (lambda v: {"calls": len(v), "captureBytesCalls": len([e for e in v if e.get("captureBytes")]), "verifyCalls": len([e for e in v if e.get("verify")]), "payloadBytes": sum(int(e.get("payloadBytes") or 0) for e in v if isinstance(e.get("payloadBytes"), (int, float))), "outcomesNone": len([e for e in v if not e.get("outcome")])})([e for e in snaps if e.get("origin") == o]) for o in sorted({e.get("origin") for e in snaps})},
        "schedulerStatsDelta": {"generations_started": sdiff("generations_started"), "generations_completed": sdiff("generations_completed"), "generations_failed": sdiff("generations_failed"), "generations_cancelled": sdiff("generations_cancelled"), "merged": sdiff("merged"), "deferred": sdiff("deferred"), "cache_writes": sdiff("cache_writes"), "late_discarded": sdiff("late_discarded"), "version_changed": sdiff("version_changed"), "digest_calls": sdiff("digest_calls"), "digest_busy": sdiff("digest_busy"), "probe_failed": sdiff("probe_failed"), "unavailable": sdiff("unavailable")},
        "cacheStatsDelta": {"hits": cdiff("hits"), "misses": cdiff("misses"), "evictions": cdiff("evictions"), "stores": cdiff("stores"), "invalidations": cdiff("invalidations"), "touches": cdiff("touches"), "read_errors": cdiff("read_errors"), "storesDoneTotal": cache_after.get("stores")},
        "cacheAfter": {"entries": cache_after.get("entries"), "bytes": cache_after.get("bytes"), "max_bytes": cache_after.get("max_bytes"), "hits": cache_after.get("hits"), "misses": cache_after.get("misses"), "evictions": cache_after.get("evictions"), "stores": cache_after.get("stores"), "touches": cache_after.get("touches"), "temp_cleaned": cache_after.get("temp_cleaned")},
        "schedulerAfter": {k: sched_after.get(k) for k in ("active_generations", "queued", "preparing", "in_flight", "generations_started", "generations_completed", "generations_failed", "generations_cancelled", "merged", "late_discarded", "cache_writes")},
        "peaksInWindow": {"activeGenerations": peak("active_generations"), "queued": peak("queued"), "preparing": peak("preparing"), "cacheEntries": peak("cacheEntries"), "cacheBytes": peak("cacheBytes"), "sampleCount": len(samples)},
        "statsAvailableForRole": {"cache": bool(cache_after), "scheduler": bool(sched_after)},
    }