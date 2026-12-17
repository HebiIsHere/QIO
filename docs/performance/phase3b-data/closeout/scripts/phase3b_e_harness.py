"""Agent E closeout independent acceptance harness library (Phase 3B R1/R2/R3/R4).
Serves a real production dist (B/S/T) with an isolated deterministic /api fixture in real
Edge headless via Playwright; real page.mouse.* / page.keyboard.* / page.mouse.wheel input.
Expected geometry is computed independently in Python from the raw fixture + measured DOM
viewport/transform, never from production culling/plan counters.
"""
from __future__ import annotations
import contextlib, http.server, json, math, os, re, socket, threading, time, traceback, hashlib, struct, zlib, sys
from pathlib import Path
from urllib.parse import urlparse, unquote
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

EDGE = os.environ.get("P3BE_EDGE") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
CLOSE = Path(r"D:\qio-dev\QIO_Phase3B_Closeout")
STAMP = "2026-01-01T00:00:00.000Z"
BOARD_ID = "e_board1"
BOARD_ID2 = "e_board2"

def hexsha(b):
    return hashlib.sha256(b if isinstance(b, (bytes, bytearray)) else b.encode("utf8")).hexdigest()

# ---------------- fixtures (synthetic only; no real user data) ----------------
def card(i, kind="text", content="合成验收正文：这是用于真实浏览器验收的测试内容。", x=None, y=None, w=240, h=150, meta=None, **kw):
    m = dict(meta or {}); m.update(kw)
    c = {"id": "c%04d" % (i+1), "kind": kind, "content": content, "meta": m,
         "x": 40 + (i % 4) * 280 if x is None else x, "y": 40 + (i // 4) * 180 if y is None else y,
         "w": w, "h": h, "checked": False, "hidden": False, "participation": "included", "version": 1,
         "folded": False, "bookmarked": False, "deleted": False, "createdAt": STAMP, "updatedAt": STAMP}
    return c

LONG_TEXT = "长正文验收段落：用于检查阅读展开后内部滚动位置在轻量/完整切换之间是否保留。\n\n" + "\n\n".join(
    "第 %02d 段。%s QIO 互动板阅读位置验收：正文长度必须超过展开区高度，才能产生真实内部滚动。" % (i+1, "验收文字" * (12 + (i % 5)))
    for i in range(26))

def fixture_probe():
    return {"boardId": BOARD_ID, "seq": 1, "updatedAt": STAMP, "participationVersion": 1, "selection": [], "groups": [], "links": [], "cards": [
        card(0, content="短文字卡：用于检查单击、拖动与双击编辑。", x=60, y=60, w=260, h=160),
        card(1, content=LONG_TEXT, x=380, y=60, w=460, h=360),
        card(2, kind="reply", content="# 成果卡标题\n\n成果正文段落，用来验证双击成果卡进入编辑而不新增卡片。", x=900, y=60, w=300, h=200),
        card(3, kind="file", content="", x=60, y=300, w=320, h=200, name="年度独立验收报告-附件名称需要完整保留不被裁剪.pdf", file={"name":"年度独立验收报告-附件名称需要完整保留不被裁剪.pdf","attachmentId":"att-e-pdf","size":2200}),
        card(4, kind="file", content="", x=440, y=480, w=320, h=200, name="2026_QIO_交互验收_截图文件名_非常长_abcdefghijklmnopqrstuvwxyz_0123456789.png", file={"name":"2026_QIO_交互验收_截图文件名_非常长_abcdefghijklmnopqrstuvwxyz_0123456789.png","attachmentId":"att-e-img","size":3800}),
        card(5, content="折叠卡片正文，验证折叠态仍可点击与展开。", x=900, y=320, w=260, h=140, folded=True),
    ]}

# ---------------- fixture HTTP server ----------------
class FixtureState:
    def __init__(self, state):
        self.state = state
        self.saved = []        # PUT /state payloads (only real writes)
        self.posts = []        # POST payloads (submissions etc)
        self.requests = []
        self.boards = [{"id": BOARD_ID, "title": "E 独立验收板"}, {"id": BOARD_ID2, "title": "E 第二板"}]
        self.boards_override = None

    def as_response(self):
        s = self.state or {}
        return {"board": {"id": s.get("boardId", BOARD_ID), "title": "E 独立验收板"}, "state": s, "seq": s.get("seq", 0),
                "baseline": None, "submissions": [], "drafts": {"drafts": {}, "updatedAt": None, "rev": 0, "keyVersions": {}},
                "pending": {"baselineSeq": None, "expressions": [], "updatedAt": None},
                "visibleRange": {"cards": s.get("cards", []), "groups": s.get("groups", []), "links": s.get("links", []),
                                 "selection": s.get("selection", []), "empty": False}}

def png_bytes(color=(40, 110, 220), w=160, h=120, split=True):
    def chunk(tpe, data): return struct.pack(">I", len(data)) + tpe + data + struct.pack(">I", zlib.crc32(tpe + data) & 0xffffffff)
    raw = b""
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            row += bytes((230, 140, 30)) if (split and x > w * 0.55) else bytes(color)
        raw += bytes(row)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")

def make_handler(state: FixtureState, dist_dir: Path):
    class Handler(http.server.SimpleHTTPRequestHandler):
        extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".js": "application/javascript", ".mjs": "application/javascript", ".css": "text/css"}
        def __init__(self, *a, **kw): super().__init__(*a, directory=str(dist_dir), **kw)
        def log_message(self, *a): pass
        def cors(self):
            self.send_header("Access-Control-Allow-Origin", "*"); self.send_header("Access-Control-Allow-Headers", "*"); self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,PATCH,OPTIONS")
        def send_json(self, obj, code=200):
            buf = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(buf))); self.cors(); self.end_headers()
            try: self.wfile.write(buf)
            except Exception: pass
        def raw(self, b, ctype):
            self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b))); self.cors(); self.end_headers()
            try: self.wfile.write(b)
            except Exception: pass
        def body_json(self):
            n = int(self.headers.get("content-length", 0) or 0); raw = self.rfile.read(n) if n else b""
            try: return json.loads(raw or b"{}")
            except Exception: return {"_raw": raw.decode("utf8", "replace")[:200]}
        def do_OPTIONS(self): self.send_response(204); self.cors(); self.end_headers()
        def do_GET(self):
            u = urlparse(self.path); path = unquote(u.path)
            if path.startswith("/api/"):
                state.requests.append(["GET", path])
                if "att-e-img" in path and path.endswith("/content"): return self.raw(png_bytes(), "image/png")
                if "att-e-pdf" in path and path.endswith("/content"): return self.raw(b"%PDF-1.4 synthetic local fixture", "application/pdf")
                if path.endswith("/content"): return self.raw(b"", "application/octet-stream")
                if path.endswith("/preview"): return self.send_json({"ok": False, "reason": "fixture: no preview"})
                if path == "/api/interactive/boards": return self.send_json({"boards": state.boards_override or state.boards})
                if path.startswith("/api/interactive/boards/") and path.endswith("/state"): return self.send_json(state.as_response())
                if path.startswith("/api/interactive/boards/") and path.endswith("/visible-range"):
                    s = state.state or {}; return self.send_json({"visibleRange": {"cards": s.get("cards", []), "groups": s.get("groups", []), "links": s.get("links", []), "selection": s.get("selection", []), "empty": False}})
                if path.startswith("/api/interactive/boards/") and path.endswith("/intents"): return self.send_json({"intents": [], "intentViews": [], "items": []})
                if path == "/api/events":
                    b = b": keepalive\n\n"; self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-cache"); self.send_header("Content-Length", str(len(b))); self.cors(); self.end_headers()
                    try: self.wfile.write(b)
                    except Exception: pass
                    return
                if path in ("/api/health", "/api/status", "/api/runtime/state"): return self.send_json({"ok": True, "status": "ok", "version": "0.0.0-test", "state": "idle"})
                return self.send_json({"ok": True, "boards": [], "items": [], "data": [], "intents": [], "executions": [], "intentViews": [], "results": [], "events": [], "status": "idle", "state": "idle", "drafts": {"drafts": {}, "updatedAt": None, "rev": 0}, "entries": []})
            return super().do_GET()
        def do_PUT(self):
            body = self.body_json(); state.requests.append(["PUT", urlparse(self.path).path]); state.saved.append({"method": "PUT", "path": self.path, "body": body, "at": time.time()})
            if isinstance(body.get("state"), dict):
                state.state = body["state"]
                s = state.state; s["seq"] = int(s.get("seq", 0) or 0) + 1
            s = state.state or {}
            resp = state.as_response()
            resp.update({"ok": True, "seq": s.get("seq", len(state.saved)), "savedAt": STAMP, "state": s})
            return self.send_json(resp)
        def do_POST(self):
            body = self.body_json(); state.requests.append(["POST", urlparse(self.path).path]); state.posts.append({"method": "POST", "path": self.path, "body": body, "at": time.time()})
            return self.send_json({"ok": True})
        def do_PATCH(self):
            body = self.body_json(); state.requests.append(["PATCH", urlparse(self.path).path]); state.saved.append({"method": "PATCH", "path": self.path, "body": body, "at": time.time()})
            return self.send_json({"ok": True})
        def do_DELETE(self):
            state.requests.append(["DELETE", urlparse(self.path).path]); return self.send_json({"ok": True})
    return Handler

class FixtureServer:
    def __init__(self, fixture, dist=None):
        self.state = FixtureState(fixture)
        self.dist = Path(dist) if dist else None
        self.httpd = None; self.thread = None
        self.url = None
    def __enter__(self):
        # if no dist: two servers would be needed; for probe we serve an empty dir plus /api on same port
        directory = self.dist if self.dist else Path(r"D:\qio-dev\QIO_Phase3B_Closeout\empty-dist")
        directory.mkdir(parents=True, exist_ok=True)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.state, directory))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True); self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.httpd.server_port
        return self
    def __exit__(self, *a):
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join(timeout=3)

# ---------------- page reader / observer (read-only; not production counters) ----------------
READ_JS = r"""
() => {
  const vp = document.querySelector(".board-viewport");
  const surface = document.querySelector(".board-surface");
  const vr = vp ? vp.getBoundingClientRect() : null;
  const sr = surface ? surface.getBoundingClientRect() : null;
  const cards = [...document.querySelectorAll('article[data-im="card"]')];
  const ids = cards.map(e => e.getAttribute("data-card-id"));
  const freq = {}; for (const id of ids) freq[id] = (freq[id] || 0) + 1;
  const frames = {};
  for (const e of cards) {
    const id = e.getAttribute("data-card-id");
    const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    frames[id] = {x:r.left, y:r.top, w:r.width, h:r.height, right:r.right, bottom:r.bottom, state:e.getAttribute("data-card-state"), display:cs.display, visibility:cs.visibility, zIndex:cs.zIndex};
  }
  const lite = document.querySelector('canvas[data-im="board-lite-canvas"]');
  let liteInfo = null, litePixels = null;
  if (lite) {
    const r = lite.getBoundingClientRect(); const cs = getComputedStyle(lite);
    liteInfo = {x:r.left,y:r.top,w:r.width,h:r.height,width:lite.width,height:lite.height,dpr:devicePixelRatio,pointerEvents:cs.pointerEvents,position:cs.position,transform:cs.transform};
    try {
      const c = lite.getContext("2d"); const d = c.getImageData(0,0,lite.width,lite.height).data; let nonzero=0, opaque=0;
      const step = Math.max(1, Math.floor(Math.sqrt(lite.width*lite.height/50000)));
      for (let y=0;y<lite.height;y+=step) for (let x=0;x<lite.width;x+=step) { const i=(y*lite.width+x)*4; const a=d[i+3]; if (a>0) { nonzero++; if (a>=250) opaque++; } }
      litePixels = {nonzero, opaque, step};
    } catch(e) { litePixels = {error:String(e)}; }
  }
  const links = [...document.querySelectorAll("[data-link-id]")].map(e => ({tag:e.tagName.toLowerCase(), id:e.getAttribute("data-link-id"), cls:e.getAttribute("class"), rect:(()=>{const r=e.getBoundingClientRect();return {x:r.left,y:r.top,w:r.width,h:r.height};})()}));
  const groupEls = [...document.querySelectorAll("[data-group-id]")];
  const groups = {};
  for (const e of groupEls) { const id=e.getAttribute("data-group-id"); (groups[id]=groups[id]||{count:0,tag:e.tagName.toLowerCase(),cls:e.getAttribute("class")}).count++; const r=e.getBoundingClientRect(); groups[id].rect={x:r.left,y:r.top,w:r.width,h:r.height}; groups[id].collapsed=e.getAttribute("data-collapsed"); }
  const toolbar = document.querySelector('[data-im="board-toolbar"]');
  const tr = toolbar ? toolbar.getBoundingClientRect() : null;
  const titles = {};
  for (const e of cards) { const id=e.getAttribute("data-card-id"); const t=e.querySelector('[data-im="card-title"]'); if (t) { const r=t.getBoundingClientRect(); const cs=getComputedStyle(t); titles[id]={text:t.textContent, x:r.left,y:r.top,w:r.width,h:r.height, scrollWidth:t.scrollWidth, clientWidth:t.clientWidth, overflow:cs.overflow, textOverflow:cs.textOverflow, whiteSpace:cs.whiteSpace}; } }
  return {href:location.href, inner:[innerWidth,innerHeight], dpr:devicePixelRatio,
    vp:vr?{x:vr.left,y:vr.top,w:vr.width,h:vr.height}:null,
    surface:sr?{x:sr.left,y:sr.top,w:sr.width,h:sr.height,transform:getComputedStyle(surface).transform}:null,
    toolbar:tr?{x:tr.left,y:tr.top,w:tr.width,h:tr.height}:null,
    domIds:ids, domFreq:freq, frames, titles,
    lite:liteInfo, litePixels, allCanvases:[...document.querySelectorAll("canvas")].map(c=>({im:c.getAttribute("data-im"),w:c.width,h:c.height,x:c.getBoundingClientRect().left,y:c.getBoundingClientRect().top})),
    links, groups, imgs:[...document.images].map(e=>({complete:e.complete,naturalWidth:e.naturalWidth,alt:e.alt})),
    activeEl: document.activeElement ? {tag:document.activeElement.tagName, im:document.activeElement.getAttribute("data-im"), ce:document.activeElement.getAttribute("contenteditable")} : null,
    bodyText: document.body.innerText.slice(0,1500)};
}
"""

# ---------------- independent geometry helpers ----------------
def parse_view(s):
    x, y, sc = [float(v) for v in s.split(",")]
    return {"x": x, "y": y, "scale": sc}

def surface_view(dom, fallback=None):
    tr = (dom.get("surface") or {}).get("transform", "") or ""
    m = re.match(r"matrix\(([^)]+)\)", tr)
    if m:
        try:
            v = [float(x) for x in m.group(1).split(",")]
            if len(v) >= 6 and v[0] > 0:
                return {"x": v[4], "y": v[5], "scale": v[0]}
        except Exception: pass
    return fallback

def expected_frame(raw_cards, view, vp, dpr=1.0, selected=None, hidden_cards=None):
    """Independent per-card screen rect + flags for a frame.
    Uses the raw fixture geometry and the MEASURED DOM viewport origin/transform."""
    s = float(view["scale"]); tx = float(view["x"]); ty = float(view["y"])
    hidden = set(hidden_cards or [])
    out = {}
    for c in raw_cards:
        cid = c["id"]
        try: x, y, w, h = float(c["x"]), float(c["y"]), float(c["w"]), float(c["h"])
        except Exception: continue
        if c.get("deleted"): continue
        sx = vp["x"] + x * s + tx; sy = vp["y"] + y * s + ty; sw = w * s; sh = h * s
        vis = (sw > 0 and sh > 0 and sx < vp["x"] + vp["w"] and sx + sw > vp["x"] and sy < vp["y"] + vp["h"] and sy + sh > vp["y"])
        out[cid] = {"x": sx, "y": sy, "w": sw, "h": sh, "visible": vis, "hidden": cid in hidden or bool(c.get("hidden")), "selected": cid in set(selected if selected is not None else [])}
    return out

# ---------------- Playwright session ----------------
class Session:
    def __init__(self, pw, dist, fixture, viewport=(1280, 800), dpr=1.0, saved_view=None, board_id=None, settle_ms=900, extra_init=""):
        self.pw = pw
        self.dist = Path(dist); self.fixture = fixture
        self.viewport = viewport; self.dpr = dpr
        self.saved_view = saved_view
        self.board_id = board_id or fixture.get("boardId", BOARD_ID)
        self.settle_ms = settle_ms
        self.extra_init = extra_init
        self.errors = []; self.console = []
    def __enter__(self):
        self.browser = self.pw.chromium.launch(executable_path=EDGE, headless=True, args=["--no-first-run", "--disable-dev-shm-usage"])
        self.context = self.browser.new_context(viewport={"width": self.viewport[0], "height": self.viewport[1]}, device_scale_factor=self.dpr, service_workers="block")
        self.server = FixtureServer(self.fixture, self.dist).__enter__()
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda e: self.errors.append("pageerror:" + str(e)[:500]))
        self.page.on("console", lambda m: self.console.append("console:" + m.text[:300]) if m.type == "error" else None)
        # Route all API origins to isolated fixture server (same origin); deterministic local only
        self.page.add_init_script(self._init_js())
        if self.extra_init:
            self.page.add_init_script(self.extra_init)
        self.page.goto(self.server.url + "/#/interactive", wait_until="domcontentloaded", timeout=30000)
        self.page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=20000)
        # Wait until the board is actually loaded: full DOM cards mounted OR lite canvas painted (low scale).
        try:
            self.page.wait_for_function("""() => { const cards=document.querySelectorAll('article[data-im=\"card\"]').length; if(cards>0) return true; const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); if(!c) return false; try { const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data; for(let i=3;i<d.length;i+=4*97){ if(d[i]>0) return true; } } catch(e) {} return false; }""", timeout=15000)
        except Exception:
            pass
        self.page.wait_for_timeout(self.settle_ms)
        return self
    def _init_js(self):
        sv = self.saved_view
        viewjs = ""
        if sv is not None:
            viewobj = sv if isinstance(sv, dict) else {"x": sv[0], "y": sv[1], "scale": sv[2]}
            viewjs = "try { localStorage.setItem('qio-board-view:' + %s, %s); localStorage.setItem('qio-board-hint-seen','1'); } catch(e) {}" % (json.dumps(self.board_id), json.dumps(json.dumps(viewobj)))
        return """
(() => {
  try { localStorage.setItem('qio-board-hint-seen','1'); } catch(e) {}
  const Orig = window.fetch ? window.fetch.bind(window) : null;
  if (Orig) window.fetch = (input, init) => {
    let u; try { u = new URL(typeof input === 'string' ? input : (input && input.url) || String(input), location.href); } catch(e) { return Orig(input, init); }
    if (u.origin === 'http://127.0.0.1:8734') return Orig(location.origin + u.pathname + u.search, init);
    return Orig(input, init);
  };
  const ES = window.EventSource;
  if (ES) window.EventSource = class extends ES { constructor(url, opts) { try { const u = new URL(String(url), location.href); if (u.origin === 'http://127.0.0.1:8734') url = location.origin + u.pathname + u.search; } catch(e) {} super(url, opts); } };
})();
""" + viewjs
    def close(self):
        try: self.context.close()
        except Exception: pass
        try: self.browser.close()
        except Exception: pass
        try: self.server.__exit__()
        except Exception: pass
    def __exit__(self, *a):
        self.close()
    @property
    def state(self):
        return self.server.state
    def snap(self):
        return self.page.evaluate(READ_JS)
    def view(self):
        """Measured surface transform: {x,y,scale} CSS pixels in viewport origin."""
        d = self.snap(); return surface_view(d)
    def shot(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path))
        return str(path)
    def settle(self, ms=350):
        self.page.wait_for_timeout(ms)

def center_of(rect):
    return [rect["x"] + rect["w"] / 2.0, rect["y"] + rect["h"] / 2.0]

def zoom_to_scale(s, target, anchor=(640, 400)):
    """Drive real wheel events until measured surface scale is target."""
    cur = s.view()
    for _ in range(80):
        cs = float(cur["scale"])
        if abs(cs - target) < 1e-4:
            return cur
        delta = -math.log(target / cs) / 0.0015
        delta = max(-600.0, min(600.0, delta))
        s.page.mouse.move(anchor[0], anchor[1])
        s.page.mouse.wheel(0, delta)
        s.page.wait_for_timeout(45)
        cur = s.view()
    return cur

def safe_wheel_to_scale(s, target, anchor=(640, 400)):
    """Real wheel zoom; stops when clamped or residual is small; returns measured view."""
    cur = s.view()
    last = None; stall = 0
    for _ in range(120):
        cs = float(cur["scale"])
        if abs(cs - target) <= max(1e-4, target * 0.002):
            return cur
        if last is not None and abs(cs - last) < 1e-6:
            stall += 1
            if stall >= 2: return cur
        else: stall = 0
        last = cs
        delta = -math.log(target / cs) / 0.0015
        delta = max(-600.0, min(600.0, delta))
        s.page.mouse.move(anchor[0], anchor[1])
        s.page.mouse.wheel(0, delta)
        s.page.wait_for_timeout(40)
        cur = s.view()
    return cur

def drag(s, start, end, steps=12, button="left", delay_ms=12, modifiers=None):
    p = s.page
    if modifiers:
        for m in modifiers: p.keyboard.down(m)
    p.mouse.move(start[0], start[1]); p.mouse.down(button=button)
    for i in range(1, steps + 1):
        p.mouse.move(start[0] + (end[0] - start[0]) * i / steps, start[1] + (end[1] - start[1]) * i / steps)
        p.wait_for_timeout(delay_ms)
    p.mouse.up(button=button)
    if modifiers:
        for m in reversed(modifiers): p.keyboard.up(m)
    p.wait_for_timeout(220)

def click(s, pos, button="left", modifiers=None, click_count=1):
    p = s.page; p.mouse.move(pos[0], pos[1])
    if modifiers:
        for m in modifiers: p.keyboard.down(m)
    p.mouse.click(pos[0], pos[1], button=button, click_count=click_count)
    if modifiers:
        for m in reversed(modifiers): p.keyboard.up(m)
    p.wait_for_timeout(220)