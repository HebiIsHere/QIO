# -*- coding: utf-8 -*-
"""Phase 4A1 lightweight real-browser performance probe (Agent E design, Lead-executed).

Measures real production dist B/T in Edge Chromium against an isolated real backend + temp SQLite +
synthetic local fixtures. Network evidence is observed with Playwright response/requestfailed events,
NOT from production cache counters.

Scenarios:
  A  repeat-reference: 8 cards all reference ONE attachment (same JPEG), all initially visible.
  B  pan-return: 8 cards each with a DIFFERENT JPEG; real mouse pan moves 4 cards fully outside the
     mount buffer (cards + lite layer unmounted), wait, then pan back; measure extra full content reads
     and return-ready timing.
  C  zoom-roundtrip: 8 distinct JPEGs; real mouse wheel 100% -> ~29% -> 100% -> ~29% -> 100%.
  D  detail (attached to scenario A or B run): open real image detail, close, reopen, restore.

Network accounting (from browser network layer, independent of app code):
  fullContentReads = GET .../api/attachments/{id}/content (no verify param) with status 200
  verifyReads      = GET .../content?verify=1 (any status)
  metadataReads    = GET /api/attachments/{id}
  cancelled        = requestfailed with abort/cancel error text
  failed           = other requestfailed or >=400 status on content/meta

No npm build/browser/backend executed from this script's design stage. Lead runs it serially.
"""
from __future__ import annotations
import argparse, base64, datetime, hashlib, io, json, math, os, re, shutil, statistics, sys, time, traceback, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
P3B_SCRIPTS = ROOT / "docs/performance/phase3b-data/scripts"
_ARGV_OUT = None
for _i, _a in enumerate(sys.argv):
    if _a == "--out" and _i + 1 < len(sys.argv):
        _ARGV_OUT = Path(sys.argv[_i + 1]).resolve()
if _ARGV_OUT is None:
    _ARGV_OUT = ROOT / ".evidence" / "phase4a1-probe"
os.environ.setdefault("QIO_F_EVIDENCE_DIR", str(_ARGV_OUT / "run-evidence"))
if str(P3B_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(P3B_SCRIPTS))

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BACKEND_PY = r"D:\qio-dev\qio\backend\.venv\Scripts\python.exe"
PIL_PY = r"C:\Users\zxy\AppData\Local\Programs\Python\Python312\python.exe"
VIEWPORT = (1656, 1026)
DPR = 1
IMAGE_W, IMAGE_H = 3200, 2400

def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def write_json(path, obj):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)

# ---------------------------------------------------------------------------
# Synthetic fixtures (distinct content; fixed pseudo-random seed per image index)
# ---------------------------------------------------------------------------
def ensure_fixtures(fixtures_dir: Path):
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = fixtures_dir / "fixtures-manifest.json"
    if manifest_path.exists():
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if all((fixtures_dir / x["file"]).exists() for x in m["images"]) and all((fixtures_dir / x["file"]).exists() for x in m.get("extras", [])):
                return m
        except Exception:
            pass
    # Use Pillow from an interpreter that has it (python312). Write a helper script and run it.
    gen = fixtures_dir.parent / "gen_fixtures.py"
    gen.write_text(PIL_GEN_SRC, encoding="utf-8")
    import subprocess
    r = subprocess.run([PIL_PY, str(gen), str(fixtures_dir)], capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError("fixture generation failed: " + (r.stderr or r.stdout)[-800:])
    return json.loads(manifest_path.read_text(encoding="utf-8"))

PIL_GEN_SRC = r'''
import sys, os, json, hashlib, random
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
W, H = 3200, 2400
images = []
# 8 distinct JPEGs: fixed per-index seed; smooth gradient + shapes + low-amplitude noise; ~2-4MB each at q=86 4:2:0
for i in range(8):
    rnd = random.Random(4100 + i)
    bg = (30 + i*22 % 200, 70 + i*31 % 170, 120 + i*17 % 120)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    # diagonal gradient bands
    for k in range(0, W, 8):
        c = ((bg[0] + k//16) % 256, (bg[1] + k//20 + i*9) % 256, (bg[2] + k//24 + i*7) % 256)
        d.line([(k, 0), (k - 600, H)], fill=c, width=10)
    # distinct large shapes
    for j in range(36):
        x0 = rnd.randrange(0, W - 200); y0 = rnd.randrange(0, H - 200)
        x1 = x0 + rnd.randrange(120, 900); y1 = y0 + rnd.randrange(120, 700)
        col = (rnd.randrange(40, 250), rnd.randrange(40, 250), rnd.randrange(40, 250))
        if j % 3 == 0: d.ellipse([x0, y0, x1, y1], fill=col)
        elif j % 3 == 1: d.rectangle([x0, y0, x1, y1], fill=col)
        else: d.polygon([(x0, (y0+y1)//2), (x1, y0), ((x0+x1)//2, y1)], fill=col)
    # textured noise to make JPEG large (2-4MB)
    try:
        import numpy as np
        arr = np.asarray(im).astype("int16")
        nrng = np.random.default_rng(9000 + i)
        noise = nrng.integers(-24, 25, size=arr.shape, dtype="int16")
        arr = np.clip(arr + noise, 0, 255).astype("uint8")
        im = Image.fromarray(arr, "RGB")
    except Exception:
        px = im.load()
        for _ in range(340000):
            x = rnd.randrange(0, W); y = rnd.randrange(0, H); px[x, y] = (rnd.randrange(0, 256), rnd.randrange(0, 256), rnd.randrange(0, 256))
    name = "photo-%02d.jpg" % (i + 1)
    p = out / name
    im.save(p, "JPEG", quality=86, subsampling=2)
    images.append({"key": "img%02d" % (i + 1), "file": name, "width": W, "height": H, "bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
extras = []
# portrait 2000x3000 JPEG
im = Image.new("RGB", (2000, 3000), (70, 140, 90)); d = ImageDraw.Draw(im)
for k in range(0, 3000, 12): d.line([(0, k), (2000, k)], fill=((60 + k//20) % 256, 140, (90 + k//30) % 256), width=6)
for j in range(24):
    rnd = random.Random(500 + j); d.ellipse([rnd.randrange(0, 1500), rnd.randrange(0, 2500), rnd.randrange(1500, 2000), rnd.randrange(2500, 3000)], fill=(rnd.randrange(100, 250), rnd.randrange(50, 180), rnd.randrange(80, 230)))
p = out / "portrait.jpg"; im.save(p, "JPEG", quality=86, subsampling=2); extras.append({"key": "portrait", "file": "portrait.jpg", "width": 2000, "height": 3000, "bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
# long screenshot 1200x6000 PNG
im = Image.new("RGB", (1200, 6000), (245, 243, 235)); d = ImageDraw.Draw(im)
for k in range(0, 6000, 180):
    d.rounded_rectangle([80, k + 40, 1120, k + 150], radius=18, fill=(225 + (k // 180) % 20, 230, 245)); d.line([(120, k + 95), (760, k + 95)], fill=(60, 70, 90), width=10); d.line([(120, k + 125), (1000, k + 125)], fill=(120, 130, 150), width=6)
p = out / "long.png"; im.save(p, "PNG", optimize=False); extras.append({"key": "long", "file": "long.png", "width": 1200, "height": 6000, "bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
# transparent PNG 1800x1200
im = Image.new("RGBA", (1800, 1200), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
d.ellipse([200, 150, 1000, 950], fill=(220, 60, 70, 235)); d.rectangle([880, 380, 1600, 1040], fill=(50, 120, 220, 210)); d.polygon([(500, 800), (900, 300), (1300, 900)], fill=(250, 200, 40, 200))
p = out / "transparent.png"; im.save(p, "PNG", optimize=False); extras.append({"key": "transparent", "file": "transparent.png", "width": 1800, "height": 1200, "bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
manifest = {"generator": "phase4a1_probe.py PIL_GEN_SRC seed=4100+i", "imageWidth": W, "imageHeight": H, "images": images, "extras": extras}
(out / "fixtures-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(manifest))
'''

# ---------------------------------------------------------------------------
# Board layout builders
# ---------------------------------------------------------------------------
CARD_IMG_W = 320
CARD_IMG_H = 240
CARD_TEXT_W = 300
CARD_TEXT_H = 160

def image_card(cid: str, x: float, y: float, attachment: dict, *, w=CARD_IMG_W, h=CARD_IMG_H):
    return {
        "id": cid, "kind": "file", "content": "", "x": x, "y": y, "w": w, "h": h,
        "checked": False, "hidden": False, "folded": False, "bookmarked": False, "deleted": False,
        "createdAt": "2026-10-15T00:00:00.000Z", "updatedAt": "2026-10-15T00:00:00.000Z",
        "meta": {"name": attachment["name"], "file": {"name": attachment["name"], "attachmentId": attachment["attachmentId"], "size": attachment["size"]},
                 "display": {"width": attachment.get("width", IMAGE_W), "height": attachment.get("height", IMAGE_H), "aspectRatio": round(attachment.get("width", IMAGE_W) / attachment.get("height", IMAGE_H), 6)}},
    }

def text_card(cid: str, x: float, y: float, index: int):
    return {"id": cid, "kind": "text", "content": "备注 %03d：普通文本卡片，不引用任何图片附件。" % index, "x": x, "y": y, "w": CARD_TEXT_W, "h": CARD_TEXT_H,
            "checked": False, "hidden": False, "folded": False, "bookmarked": False, "deleted": False,
            "createdAt": "2026-10-15T00:00:00.000Z", "updatedAt": "2026-10-15T00:00:00.000Z", "meta": {}, "checkedAt": None, "bookmarkedAt": None}

def grid_layout(attachments_by_slot, *, cols=4, start_x=90, start_y=80, gap_x=36, gap_y=34):
    """Return cards for a grid where each slot may be an image attachment or None (text)."""
    cards = []
    for idx, att in enumerate(attachments_by_slot):
        col = idx % cols; row = idx // cols
        x = start_x + col * (CARD_IMG_W + gap_x); y = start_y + row * (CARD_IMG_H + gap_y)
        if att is None: cards.append(text_card("t%05d" % (idx + 1), x, y, idx + 1))
        else: cards.append(image_card("i%05d" % (idx + 1), x, y, att))
    return cards

def state_payload(board_id, seq, cards):
    return {"boardId": board_id, "seq": int(seq), "updatedAt": "2026-12-19T00:00:00.000Z", "cards": cards, "groups": [], "links": [], "selection": [], "participationVersion": 1}

# ---------------------------------------------------------------------------
# Network observation (Playwright events)
# ---------------------------------------------------------------------------
def is_backend_url(url: str, backend_port: int):
    try:
        u = urllib.parse.urlparse(url)
        return u.hostname in ("127.0.0.1", "localhost") and u.port == backend_port
    except Exception:
        return False

def attach_network_observer(page, backend_port: int):
    log = {"events": [], "inflight": {}}
    def on_request(req):
        if not is_backend_url(req.url, backend_port): return
        path = urllib.parse.urlparse(req.url).path
        if not (path.startswith("/api/attachments/") or path.startswith("/api/interactive/")): return
        log["inflight"][req] = {"t": time.time(), "method": req.method, "url": req.url, "path": path}
    def on_response(resp):
        req = resp.request
        if not is_backend_url(resp.url, backend_port): return
        info = log["inflight"].pop(req, None) or {"t": time.time(), "method": req.method, "url": resp.url, "path": ""}
        path = urllib.parse.urlparse(resp.url).path
        try: q = urllib.parse.parse_qs(urllib.parse.urlparse(resp.url).query)
        except Exception: q = {}
        hdrs = {}
        try: hdrs = {k.lower(): v for k, v in resp.headers.items()}
        except Exception: pass
        is_att = path.startswith("/api/attachments/")
        kind = "other"
        if is_att and path.endswith("/content"):
            kind = "verify" if q.get("verify") == ["1"] else "content"
        elif is_att and re.match(r"^/api/attachments/[^/]+$", path) and req.method == "GET":
            kind = "metadata"
        elif is_att and (req.method in ("DELETE",) or path.endswith("/relocate")):
            kind = "mutation"
        elif path.startswith("/api/interactive/"):
            kind = "board"
        ev = {"t": time.time(), "t0": info["t"], "method": req.method, "kind": kind, "path": path, "status": resp.status,
              "url": resp.url.split("?")[0] if "?" in resp.url else resp.url,
              "bytes": int(hdrs.get("content-length") or 0) if kind == "content" and resp.status == 200 else 0,
              "contentVersionHeader": hdrs.get("x-qio-content-version", ""),
              "resourceType": req.resource_type}
        # actual body size from response if content-length missing (chunked): use resp.body length for content 200 only if needed
        log["events"].append(ev)
    def on_failed(req):
        if not is_backend_url(req.url, backend_port): return
        info = log["inflight"].pop(req, None) or {"t": time.time(), "method": req.method, "url": req.url, "path": ""}
        failure = ""
        try: failure = str(req.failure or "")
        except Exception: pass
        path = urllib.parse.urlparse(req.url).path
        kind = "content"
        if path.endswith("/content"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.url).query)
            kind = "verify" if q.get("verify") == ["1"] else "content"
        elif not path.startswith("/api/attachments/"): kind = "other"
        log["events"].append({"t": time.time(), "t0": info["t"], "method": req.method, "kind": kind, "failedKind": kind, "path": path, "status": 0, "error": failure[:160], "aborted": ("abort" in failure.lower() or "cancel" in failure.lower()), "url": req.url.split("?")[0]})
    page.on("request", on_request)
    page.on("response", on_response)
    page.on("requestfailed", on_failed)
    return log

def events_since(log, t_start: float):
    return [e for e in log["events"] if e.get("t", 0) >= t_start]

def summarize_events(events):
    content = [e for e in events if e.get("kind") == "content" and "failedKind" not in e and e.get("status") == 200]
    content_failed = [e for e in events if e.get("kind") == "content" and "failedKind" not in e and e.get("status") not in (200,)]
    verify = [e for e in events if e.get("kind") == "verify" and "failedKind" not in e]
    metadata = [e for e in events if e.get("kind") == "metadata"]
    aborted = [e for e in events if "failedKind" in e and e.get("aborted")]
    failed = [e for e in events if "failedKind" in e and not e.get("aborted")] + [e for e in events if "failedKind" not in e and e.get("status", 0) != 0 and e.get("status", 0) >= 400 and e.get("path", "").startswith("/api/attachments/")]
    return {
        "fullContentReads": len(content),
        "contentBytes": sum(int(e.get("bytes") or 0) for e in content),
        "content200Statuses": sorted({e.get("status") for e in content}),
        "contentPaths": [e.get("path") for e in content],
        "verifyReads": len(verify),
        "verifyStatuses": sorted({e.get("status") for e in verify}),
        "metadataReads": len(metadata),
        "cancelledRequests": len(aborted),
        "failedRequests": len(failed),
        "eventsInWindow": len([e for e in events if e.get("kind") in ("content", "verify", "metadata")]),
        "contentVersionsObserved": sorted({e.get("contentVersionHeader") for e in content if e.get("contentVersionHeader")}),
    }

# ---------------------------------------------------------------------------
# Browser wrapper (same observer-injected production serving as phase3b_f_browser,
# but with our own Playwright network observer attached FIRST so it sees raw wire traffic).
# ---------------------------------------------------------------------------
class BrowserSession:
    """One persistent Edge browser + context + page per version; samples reuse it without restart."""
    def __init__(self, pw, dist: Path, url: str, token: str, backend_port: int, out_dir: Path, version_label: str):
        from playwright.sync_api import sync_playwright as _sp
        self.version = version_label
        self.dist = Path(dist).resolve()
        self.url = url
        self.backend_port = int(backend_port)
        self.out_dir = Path(out_dir)
        self.browser = pw.chromium.launch(executable_path=EDGE, headless=True, args=["--disable-dev-shm-usage", "--no-first-run", "--disable-background-timer-throttling", "--disable-renderer-backgrounding"])
        self.context = self.browser.new_context(viewport={"width": VIEWPORT[0], "height": VIEWPORT[1]}, device_scale_factor=DPR, service_workers="block")
        self.external = []
        def block(route):
            self.external.append(route.request.url[:300]); route.abort()
        self.context.route(re.compile(r"^https?://(?!127\.0\.0\.1(?::|/|$)|localhost(?::|/|$))"), block)
        self.page = self.context.new_page()
        self.page_errors = []; self.console = []; self.failed = []; self.requests = []
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)[:500]))
        self.page.on("console", lambda m: self.console.append({"type": m.type, "text": m.text[:350]}) if m.type == "error" else None)
        self.page.on("requestfailed", lambda r: self.failed.append({"url": r.url[:280], "error": str(r.failure)[:180]}))
        self.page.on("request", lambda r: self.requests.append({"url": r.url[:280], "method": r.method, "resource": r.resource_type}))
        self.network = attach_network_observer(self.page, self.backend_port)
        self.page.add_init_script("window.__fConfig = { backendPort: %s };" % json.dumps(str(self.backend_port)))
        obs_init = (P3B_SCRIPTS / "phase3b_f_observer_init.js").read_text(encoding="utf-8").replace('"__TOKEN__"', json.dumps(token))
        self.page.add_init_script(obs_init)
        self.page.add_init_script("""(() => { const cfg=window.__fConfig||{}; const port=String(cfg.backendPort||"8738"); const isDefault=(u)=> (u.hostname==="127.0.0.1"||u.hostname==="localhost") && u.port==="8734"; const orig=window.fetch.bind(window); window.fetch=async function(input,opts){ let u; try{u=new URL(typeof input==="string"?input:(input&&input.url)||String(input),location.href);}catch(e){return orig(input,opts);} if(isDefault(u)){ return orig("http://127.0.0.1:"+port+u.pathname+u.search, opts && Object.assign({},opts,{mode:"cors"})); } return orig(input,opts); }; const OrigES=window.EventSource; if(OrigES){ window.EventSource=class extends OrigES { constructor(url,o){ try{ const u=new URL(String(url),location.href); if(isDefault(u)) url="http://127.0.0.1:"+port+u.pathname+u.search; }catch(e){} super(url,o); } }; } })();""")
        self.cdp = self.context.new_cdp_session(self.page)
        self.cdp.send("Performance.enable")
        self.loaded = False

    def open_board(self, board_id: str = "", round_no: int = 0):
        """Force a fresh document (new JS realm) for each independent sample; browser+context persist across samples.
        about:blank -> app URL guarantees full module state teardown (pool at module scope is fresh per document);
        within a sample there is no refresh/restart/context recreation."""
        t_nav = time.time()
        self.page.goto("about:blank", wait_until="load", timeout=15000)
        self.page.goto(self.url + "/#/", wait_until="load", timeout=30000)
        self.page.wait_for_function("()=>{const e=document.querySelector('[data-target-mode=\"interactive\"]'); return !!(e && e.getBoundingClientRect().width>0);}", timeout=30000)
        self.page.wait_for_function("()=>window.__fTransport !== undefined && window.__fCanvas !== undefined", timeout=6000)
        return self.enter_interactive(t_nav)

    def enter_interactive(self, t_nav=None):
        p = self.page
        p.evaluate("""() => {
          if (window.__p41) return;
          window.__p41 = {frames:0, lastPaint:0};
          const tick = () => { window.__p41.frames++; window.__p41.lastPaint = performance.now(); requestAnimationFrame(tick); };
          requestAnimationFrame(tick);
        }""")
        sel = '[data-target-mode="interactive"]'
        p.wait_for_function("(sel)=>{const e=document.querySelector(sel); if(!e)return false; const r=e.getBoundingClientRect(); return r.width>0&&r.height>0;}", arg=sel, timeout=15000)
        pt = p.evaluate("(sel)=>{const e=document.querySelector(sel); const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}", sel)
        p.mouse.move(pt["x"], pt["y"]); p.wait_for_timeout(40)
        t_click = time.time()
        p.mouse.click(pt["x"], pt["y"])
        p.wait_for_function("()=>!!document.querySelector('.board-viewport .board-surface')", timeout=30000)
        t_board = time.time()
        wait_frames(p, 1)
        return {"t_nav": t_nav or t_click, "t_click": t_click, "t_board": t_board, "clickPoint": pt}

    def surface_view(self):
        return self.page.evaluate("""() => {
          const vp = document.querySelector('.board-viewport'); const s = document.querySelector('.board-surface');
          if (!vp || !s) return null;
          const r = vp.getBoundingClientRect(); const tr = getComputedStyle(s).transform;
          let tx=0,ty=0,scale=1;
          if (tr && tr !== 'none') { const m = tr.match(/matrix[(]([^)]+)[)]/); if (m) { const a=m[1].split(',').map(Number); tx=a[4]; ty=a[5]; scale=a[0]; } }
          return {left:r.left, top:r.top, width:r.width, height:r.height, tx, ty, scale};
        }""")

    def dom_cards(self):
        return self.page.evaluate("""() => [...document.querySelectorAll('[data-im="card"][data-card-id]')].map(e => { const r=e.getBoundingClientRect(); return {id:e.getAttribute('data-card-id'), x:r.x, y:r.y, w:r.width, h:r.height, state:e.getAttribute('data-card-state')||''}; })""")

    def card_imgs(self):
        return self.page.evaluate("""() => [...document.querySelectorAll('[data-im="card"][data-card-id]')].map(e => {
          const id = e.getAttribute('data-card-id');
          const cover = e.querySelector('img[data-im="card-cover-img"]');
          const detail = e.querySelector('img[data-im="card-image-detail-img"]');
          const img = cover || detail;
          const canvas = e.querySelector('canvas');
          return {id, hasCover:!!cover, hasDetail:!!detail, complete: img ? !!img.complete : false, naturalWidth: img ? img.naturalWidth : 0, naturalHeight: img ? img.naturalHeight : 0,
                  src: img ? (img.currentSrc || img.src || '').slice(0, 120) : '', detailState: e.getAttribute('data-card-state') || '', state: e.getAttribute('data-card-state') || ''};
        })""")

    def lite_info(self):
        return self.page.evaluate("""() => { const c=document.querySelector('canvas[data-im="board-lite-canvas"]'); if(!c) return {present:false, paintedCount:0, width:0, height:0};
          let nonzero=0, opaque=0, sampled=0, colors={};
          try { const ctx=c.getContext('2d'); const img=ctx.getImageData(0,0,c.width,c.height); const d=img.data; for(let y=0;y<c.height;y+=12) for(let x=0;x<c.width;x+=12){ const i=(y*c.width+x)*4; sampled++; if(d[i+3]>0){nonzero++; const k=(d[i]>>4)+','+(d[i+1]>>4)+','+(d[i+2]>>4); colors[k]=(colors[k]||0)+1;} if(d[i+3]===255) opaque++; } } catch(e) { return {present:true, error:String(e), paintedCount:Number(c.dataset.liCardCount||0), width:c.width, height:c.height}; }
          return {present:true, paintedCount:Number(c.dataset.liCardCount||0), width:c.width, height:c.height, sampled, nonzero, opaque, uniqueQuantizedColors:Object.keys(colors).length, topColors:Object.entries(colors).sort((a,b)=>b[1]-a[1]).slice(0,6)}; }""")

    def cdp_metrics(self):
        try:
            ms = self.cdp.send("Performance.getMetrics")["metrics"]
            return {x["name"]: x["value"] for x in ms}
        except Exception as ex:
            return {"error": str(ex)[:160]}

    def heap(self):
        try: return self.cdp.send("Runtime.getHeapUsage")
        except Exception as ex: return {"error": str(ex)[:160]}

    def close(self):
        try: self.context.close()
        except Exception: pass
        try: self.browser.close()
        except Exception: pass

def wait_frames(page, n=2):
    return page.evaluate("(n)=>new Promise(res=>{let i=0; const f=()=>{ if(++i>=n)res(true); else requestAnimationFrame(f); }; requestAnimationFrame(f); })", n)

def wait_for_images(page, expected_cards: list[str], timeout_ms=25000, *, require_cover=True):
    """Wait until every expected card id is mounted and has a decoded <img> (or detail). Returns {ok, elapsedMsSince, details}."""
    t0 = time.time()
    deadline = t0 + timeout_ms / 1000.0
    last = None
    while time.time() < deadline:
        try:
            cards = page.evaluate("""(expected) => {
              const out = {found:0, ready:0, rows:[]};
              for (const id of expected) {
                const e = document.querySelector('[data-im="card"][data-card-id="'+id+'"]');
                if (!e) { out.rows.push({id, mounted:false}); continue; }
                out.found++;
                const cover = e.querySelector('img[data-im="card-cover-img"]');
                const detail = e.querySelector('img[data-im="card-image-detail-img"]');
                const img = cover || detail;
                const ok = !!(img && img.complete && img.naturalWidth > 0 && img.naturalHeight > 0);
                const src = img ? (img.currentSrc || img.src || '') : '';
                if (ok && src.startsWith('blob:')) out.ready++;
                out.rows.push({id, mounted:true, hasCover:!!cover, hasDetail:!!detail, ready:ok, blobUrl: src.startsWith('blob:'), naturalWidth: img?img.naturalWidth:0, naturalHeight: img?img.naturalHeight:0, state: e.getAttribute('data-card-state')||''});
              }
              return out;
            }""", expected_cards)
            last = cards
            if cards["found"] == len(expected_cards) and cards["ready"] == len(expected_cards):
                wait_frames(page, 2)
                return {"ok": True, "wallMs": round((time.time() - t0) * 1000.0, 2), "details": cards["rows"]}
        except Exception as ex:
            last = {"error": str(ex)[:200]}
        time.sleep(0.02)
    return {"ok": False, "wallMs": round((time.time() - t0) * 1000.0, 2), "details": (last or {}).get("rows", last)}

def wait_until_quiet(page, backend, board_id: str, *, stable_reads=3, interval_s=0.12, timeout_s=4.0):
    """Wait until server-side board state read is quiescent (no new seq) for stable_reads reads."""
    t_end = time.time() + timeout_s
    last_seq = None; stable = 0
    while time.time() < t_end:
        try:
            st = backend.req("/api/interactive/boards/%s/state" % board_id)
            seq = st.get("seq")
            if seq == last_seq: stable += 1
            else: stable = 0; last_seq = seq
            if stable >= stable_reads: return {"seq": seq, "stable": True}
        except Exception:
            pass
        time.sleep(interval_s)
    return {"seq": last_seq, "stable": False}

def get_board_state(backend, board_id: str):
    return backend.req("/api/interactive/boards/%s/state" % board_id).get("state") or {}

def state_business_digest(state):
    """Same semantic digest basis as phase3b fixtures (ignores save envelope seq/updatedAt)."""
    cards = []
    keys = ("id", "kind", "content", "meta", "x", "y", "w", "h", "checked", "hidden", "participation", "folded", "bookmarked", "deleted")
    for c in state.get("cards", []): cards.append({k: c.get(k) for k in keys})
    gs = [{k: g.get(k) for k in ("id", "name", "defaultName", "ordered", "x", "y", "w", "h", "members", "collapsed", "deleted")} for g in state.get("groups", [])]
    ls = [{k: l.get(k) for k in ("id", "src", "dst", "direction", "meaning", "curve", "deleted")} for l in state.get("links", [])]
    norm = {"cards": cards, "groups": gs, "links": ls, "selection": state.get("selection", []), "participationVersion": state.get("participationVersion")}
    raw = json.dumps(norm, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "counts": {"cards": len(cards), "groups": len(gs), "links": len(ls)}, "bytes": len(raw)}

def upload_fixtures(backend, fixtures_dir: Path, fixture_manifest: dict, out: Path):
    """Upload synthetic fixtures via the real authenticated upload route (octet-stream + X-QIO-Name). Idempotent per backend data dir."""
    out.mkdir(parents=True, exist_ok=True)
    cache_path = out / "uploads.json"
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("created"):
                return cached
        except Exception:
            pass
    created = {}; failed = {}
    items = list(fixture_manifest["images"]) + list(fixture_manifest.get("extras", []))
    for i, item in enumerate(items):
        key = item["key"]; raw = (fixtures_dir / item["file"]).read_bytes()
        name = item["file"]
        kind = "browser_upload"
        headers = {"X-QIO-Name": urllib.parse.quote(name), "X-QIO-Source-Kind": kind, "X-QIO-User-Note": urllib.parse.quote("phase4a1 synthetic fixture"), "Content-Type": "application/octet-stream"}
        req = urllib.request.Request("http://127.0.0.1:%d/api/attachments/upload" % backend.port, data=raw, headers={"Authorization": "Bearer " + backend.token, **headers}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                res = json.loads(r.read())
            att = res.get("attachment") or res
            aid = att.get("id") or att.get("attachment_id")
            if not aid: raise RuntimeError("upload returned no attachment id: " + json.dumps(res)[:200])
            created[key] = {"attachmentId": aid, "name": name, "file": item["file"], "size": item["bytes"], "sha256": item["sha256"], "width": item.get("width"), "height": item.get("height"), "state": att.get("state"), "kind": att.get("kind"), "source_kind": att.get("source_kind")}
        except Exception as ex:
            failed[key] = str(ex)[:300]
        write_json(out / "uploads-progress.json", {"created": created, "failed": failed})
    if failed:
        raise RuntimeError("fixture upload failed: " + json.dumps(failed)[:600])
    cache_path.write_text(json.dumps({"created": created, "failed": failed}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"created": created, "failed": failed}

def attachment_info(backend, attachment_id: str):
    try:
        r = backend.req("/api/attachments/%s" % attachment_id)
        a = r.get("attachment") or r
        return {"id": a.get("id") or a.get("attachment_id"), "name": a.get("name") or a.get("filename"), "size": a.get("size_bytes") or a.get("size"), "state": a.get("state"), "kind": a.get("kind"), "sha256": a.get("sha256"), "source_kind": a.get("source_kind"), "availability": a.get("availability"), "file_id": a.get("file_id")}
    except Exception as ex:
        return {"error": str(ex)[:240]}

def wait_state_after_images(page, backend, board_id: str, expected_ids: list, timeout_s=6.0):
    """Wait for backend board state to include expected card ids and (display) pending writes settle."""
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        try:
            st = get_board_state(backend, board_id)
            ids = {c.get("id") for c in st.get("cards", [])}
            last = st
            if all(i in ids for i in expected_ids):
                break
        except Exception:
            pass
        time.sleep(0.1)
    # wait for any in-flight pending patches (display etc.) to settle
    time.sleep(0.15)
    return last or {}

def write_state(backend, board_id: str, cards: list, *, view=None, note=""):
    cur = backend.req("/api/interactive/boards/%s/state" % board_id)
    seq = int(cur.get("seq") or 0)
    payload = state_payload(board_id, seq, cards)
    res = backend.req("/api/interactive/boards/%s/state" % board_id, {"state": payload, "reason": "phase4a1-probe:" + note}, method="PUT")
    st = backend.req("/api/interactive/boards/%s/state" % board_id)
    return {"seqBefore": seq, "seqAfter": st.get("seq"), "digest": state_business_digest(st.get("state") or {})}

# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
def layout_attachment(up: dict, key: str):
    c = up["created"][key]
    return {"key": key, "attachmentId": c["attachmentId"], "name": c["name"], "size": c["size"], "width": c.get("width") or IMAGE_W, "height": c.get("height") or IMAGE_H}

def scenario_A_cards(up):
    att = layout_attachment(up, "img01")
    # 8 cards all reference the SAME attachment, spread in a 4x2 grid fully inside initial viewport.
    cards = []
    for idx in range(8):
        col = idx % 4; row = idx // 4
        x = 70 + col * (CARD_IMG_W + 30); y = 70 + row * (CARD_IMG_H + 28)
        cards.append(image_card("a%05d" % (idx + 1), x, y, att))
    return cards

def scenario_B_cards(up):
    # 8 distinct images: 4 above (row 1), 4 below (row 3) with row 2 text; at 100% only row1 fully visible and row2 mostly;
    # panning down by ~600 CSS px puts row1 outside mount buffer. Simpler: 8 distinct images fully visible in top area row,
    # then pan right by ~1500 px to move first 4 out. We'll use a wide horizontal layout: 8 images in one row at y=70,
    # x = 70, 360, 650, 940, 1230, 1520, 1810, 2100 (width 260, gap 30) -> viewport ~1656 wide shows first ~4.
    # For "8 initially visible", use two rows of 4 at 100% with the same gap: rows y=70 and y=335 (240 high -> ends 575) fully inside 1026 viewport.
    # Pan moves the view down so row 1 (4 cards) leaves mount buffer while row2 stays; then return.
    cards = []
    for idx in range(8):
        col = idx % 4; row = idx // 4
        att = layout_attachment(up, "img%02d" % (idx + 1))
        x = 70 + col * (CARD_IMG_W + 30); y = 70 + row * (CARD_IMG_H + 26)
        cards.append(image_card("b%05d" % (idx + 1), x, y, att))
    return cards

def scenario_C_cards(up):
    cards = []
    for idx in range(8):
        col = idx % 4; row = idx // 4
        att = layout_attachment(up, "img%02d" % (idx + 1))
        x = 70 + col * (CARD_IMG_W + 30); y = 70 + row * (CARD_IMG_H + 26)
        cards.append(image_card("c%05d" % (idx + 1), x, y, att))
    return cards

def empty_state_cards():
    return {"name": "phase4a1-empty", "cards": [], "groups": [], "links": [], "initialView": {"x": 0, "y": 0, "scale": 1}}

def serve_identity(dist_dir: Path):
    from urllib.request import urlopen
    files = sorted(p for p in Path(dist_dir).rglob("*") if p.is_file())
    h = hashlib.sha256(); total = 0
    for p in files:
        rel = p.relative_to(dist_dir).as_posix(); total += p.stat().st_size
        h.update(rel.encode("utf-8") + b"\x00" + sha256_file(p).encode("ascii") + b"\n")
    ident = {"distTreeSha256": h.hexdigest(), "distFileCount": len(files), "distBytes": total}
    return ident

def pause(ms):
    import time as _t; _t.sleep(ms / 1000.0)

def board_metrics_for_event(browser: BrowserSession, expected_ids: list, timeout_ms=25000):
    r = wait_for_images(browser.page, expected_ids, timeout_ms=timeout_ms)
    return r

def find_blank_point(browser: BrowserSession, prefer_y_frac=0.5):
    """Find a blank board-viewport point (not on any card / toolbar) for wheel anchoring."""
    return browser.page.evaluate("""(frac) => {
      const vp = document.querySelector('.board-viewport'); if (!vp) return null;
      const r = vp.getBoundingClientRect();
      const xs = [0.5, 0.25, 0.75, 0.12, 0.88];
      for (const xf of xs) {
        for (let dy = -200; dy <= 200; dy += 20) {
          const x = r.left + r.width * xf; const y = r.top + r.height * frac + dy;
          const e = document.elementFromPoint(x, y);
          if (e && (e.classList && (e.classList.contains('board-viewport') || e.classList.contains('board-surface') || e.classList.contains('board-lite-layer')))) return {x, y};
        }
      }
      return {x: r.left + r.width / 2, y: r.top + r.height / 2, fallback: true};
    }""", prefer_y_frac)

def mouse_pan(page, start, dx, dy, steps=14, step_ms=16):
    """Real real-pointer pan: mouse down on blank viewport point, move, up. Returns wall wall-clock ms.
    (Use real mouse events; the production canvas handles pointerdown/move/up on .board-viewport.)
    """
    import time as _t
    t0 = _t.perf_counter()
    page.mouse.move(start["x"], start["y"])
    page.wait_for_timeout(30)
    page.mouse.down()
    page.wait_for_timeout(20)
    for i in range(1, steps + 1):
        page.mouse.move(start["x"] + dx * i / steps, start["y"] + dy * i / steps)
        page.wait_for_timeout(step_ms)
    page.mouse.up()
    return round((_t.perf_counter() - t0) * 1000.0, 2)

def current_view(browser: BrowserSession):
    return browser.surface_view()

def reset_and_open(browser: BrowserSession, backend, board_id: str, cards: list, *, view_note=""):
    """Write board state from backend (outside timing), then navigate to fresh production app document and click into the board.
    This resets the page's in-memory resource pool (new JS realm); the browser/context stay alive across samples."""
    write_state(backend, board_id, cards, note="reset:" + view_note)
    browser.open_board(board_id, 0)
    # wait for initial board to show the fixture: use expected card ids from state (all cards should be mounted; first 8 images expected)
    return browser

def wait_board_cards_visible(browser: BrowserSession, expected_ids: list, timeout_ms=20000):
    """Wait until the expected cards are mounted (state refresh)."""
    t0 = time.time()
    while (time.time() - t0) * 1000 < timeout_ms:
        try:
            ids = browser.page.evaluate("() => [...document.querySelectorAll('[data-im=\"card\"][data-card-id]')].map(e=>e.getAttribute('data-card-id'))")
            if all(i in ids for i in expected_ids):
                wait_frames(browser.page, 2)
                return {"ok": True, "mounted": ids, "wallMs": round((time.time() - t0) * 1000.0, 2)}
        except Exception:
            pass
        time.sleep(0.05)
    return {"ok": False, "mounted": []}

def snapshot_memory(browser: BrowserSession, phase: str, extra=None):
    try:
        heap = browser.heap()
        heap_used = heap.get("usedSize") if isinstance(heap, dict) else None
        heap_total = heap.get("totalSize") if isinstance(heap, dict) else None
        met = browser.cdp_metrics()
        dom = None
        try: dom = browser.cdp.send("Memory.getDOMCounters")
        except Exception: pass
        img = browser.card_imgs()
        return {"phase": phase, "jsHeapUsedBytes": heap_used, "jsHeapTotalBytes": heap_total, "domCounters": dom, "blobUrls": len(set(x.get("src") for x in img if (x.get("src") or "").startswith("blob:"))), "imgEls": len(img), "cdp": met, **(extra or {})}
    except Exception as ex:
        return {"phase": phase, "error": str(ex)[:200]}

def process_tree_memory(pid: int):
    """Sum working set / private bytes of the owned process tree rooted at pid (browser + renderer children).
    Recorded as process-group RSS-like sums; NOT app-exclusive; shared memory can be double counted across processes."""
    try:
        import psutil
        root = psutil.Process(pid)
        procs = [root] + root.children(recursive=True)
        rss = 0; private = 0; n = 0
        for p in procs:
            try:
                mi = p.memory_info(); rss += getattr(mi, "rss", 0); private += getattr(mi, "private", 0) or getattr(mi, "uss", 0) or 0; n += 1
            except Exception: pass
        return {"processCount": n, "rssBytesSum": rss, "privateBytesSum": private, "note": "sum over browser+renderer process tree; shared pages may be counted more than once; not app-exclusive memory"}
    except Exception as ex:
        return {"error": str(ex)[:160]}

def record_click_outside_board(page):
    """Click a safe blank viewport point to deselect cards (no business change: selection not persisted here)."""
    pt = find_blank_point(page)
    if pt and not pt.get("fallback"):
        page.mouse.click(pt["x"], pt["y"]); page.wait_for_timeout(80)

# ---------------------------------------------------------------------------
# Scenario runners (single sample)
# ---------------------------------------------------------------------------
def run_sample_scenario_A(pw, static, backend, board_id, up, out_dir, version, *, warmup, round_no, order_index, do_detail=False):
    dist_dir = Path(static["dist"]); ver_url = static["url"]
    cards = scenario_A_cards(up)
    expected = [c["id"] for c in cards]
    sample = {"orderIndex": order_index, "scenario": "A", "version": version, "warmup": warmup, "round": round_no, "startedAt": now_iso(), "valid": False, "invalidReasons": [], "errors": [], "steps": {}}
    browser = None
    try:
        reset_and_open_placeholder = None
        # reset board state and open fresh document
        write_state(backend, board_id, cards, note="A")
        # create BrowserSession once per version is Lead's job; here reuse a session factory caller provides? We'll create per call here for simplicity/refresh state:
        browser = BrowserSession(pw, dist_dir, ver_url, backend.token, backend.port, out_dir, version)
        # verify static origin serves exact dist bytes
        from urllib.request import urlopen
        with urlopen(ver_url + "/index.html", timeout=10) as resp: served = resp.read()
        if served != (dist_dir / "index.html").read_bytes():
            raise RuntimeError("served index.html does not match dist directory for " + version)
        t0 = time.time()
        # NETWORK LOG: ignore requests from previous page/document; attach starts at page creation.
        # fresh navigation: init scripts add an Authorization header on loopback fetch; that's a test-harness-only transport (no app bypass)
        browser.open_board(board_id, 0)
        wait_board_cards_visible(browser, expected, timeout_ms=25000)
        # fix-visible: wait for images (decoded covers)
        # Wait until the initial read burst settles AND all visible images decoded
        imgwait = wait_for_images(browser.page, expected, timeout_ms=30000)
        # also wait until network has been quiet for a short window (in-flight settle)
        quiet_t0 = time.time()
        while time.time() - quiet_t0 < 2.5:
            evs = events_since(browser.network, t0)
            inflight_now = [e for e in evs if e.get("kind") == "content" and "failedKind" not in e and e.get("status") is None]
            # use time gap since last content/verify/metadata event
            recent = [e for e in evs if e.get("kind") in ("content", "verify", "metadata", "board")]
            if recent and time.time() - max(e.get("t", 0) for e in recent) > 0.5:
                break
            time.sleep(0.08)
        t_ready = time.time()
        evs = events_since(browser.network, t0)
        # Determine ready timing: from page navigation start? Use t0 as reset/open start (includes navigation); and record first content request -> all ready too.
        net = summarize_events(evs)
        ui_state = browser.page.evaluate("""() => ({cards: document.querySelectorAll('[data-im="card"][data-card-id]').length, liteCanvas: !!document.querySelector('canvas[data-im="board-lite-canvas"]'), stage: !!document.querySelector('[data-im="interactive-stage"]')})""")
        state_after = get_board_state(backend, board_id)
        images = browser.card_imgs()
        state_digest = state_business_digest(state_after)
        saved_ok = None
        try:
            base_state_cards = [c for c in state_after.get("cards", []) if c.get("id") in expected]
            # count cards where meta.display was added (expected? fixture pre-wrote display, so none expected)
            saved_ok = all(c.get("x") == next((b for b in cards if b["id"] == c["id"]), {}).get("x") and c.get("w") == CARD_IMG_W for c in base_state_cards)
        except Exception:
            saved_ok = False
        sample["steps"]["initial"] = {
            "wallMsFromOpenStart": round((t_ready - t0) * 1000.0, 2),
            "allImagesReadyMs": (round(imgwait["wallMs"], 2) if imgwait.get("ok") else None),
            "readyOk": imgwait.get("ok"), "images": images, "network": net, "ui": ui_state,
            "expectedCardCount": len(expected), "mountedCount": ui_state.get("cards", 0),
            "stateDigest": state_digest, "geometryUnchangedVsFixture": saved_ok,
        }
        sample["invalidReasons"].append("images-not-all-ready") if not imgwait.get("ok") else None
        if ui_state.get("cards", 0) != len(expected): sample["invalidReasons"].append("mounted-count-%s" % ui_state.get("cards"))
        if net["failedRequests"] > 0: sample["invalidReasons"].append("failed-requests:%s" % net["failedRequests"])

        # ----- D detail optional (scenario A completion) -----
        if do_detail:
            detail_steps = {}
            try:
                # choose first card, open detail. If card auto-detail at 320x240? short=240>=200 & area=76800 <117600 => not auto.
                # fallback only for extreme ratio images; for normal 4:3 no toggle visible. Use test route via real UI: detail requires explicit open button only for extreme; for normal 4:3 the product opens detail automatically when card is enlarged enough.
                # So make detail action realistic: resize card through real UI? Simpler & honest: use first card with card size >= detail threshold? But scenario A uses 320x240 normal. We can invoke detail through the real header toggle only if visible; else product rule says normal images open detail when enlarged. Use an extreme-long/portrait fixture card as detail target? For scenario A the product requirement "open image detail" needs a real user path.
                # Approach: after A normal, perform detail on first card by resizing it (via card resize handle) to auto-detail? That writes board state (user action) and changes fixture - not ideal. Alternative: place one extra card with long image and small card size where fallback eye button is shown; click it opens detail (user-visible path for extreme image).
                pass
            except Exception as ex:
                sample["errors"].append("detail:" + str(ex)[:200])
        sample["valid"] = len(sample["invalidReasons"]) == 0
    except Exception as ex:
        import traceback as _tb
        sample["errors"].append("exception:" + str(ex)[:400] + " | " + _tb.format_exc()[-800:])
    finally:
        if browser is not None:
            try: browser.close()
            except Exception: pass
        sample["finishedAt"] = now_iso()
    return sample

# ---------------------------------------------------------------------------
# Core measurement runner (fresh document via navigation per sample; same browser/context per version)
# ---------------------------------------------------------------------------
def layout_A(up):
    att = layout_attachment(up, "img01")
    cards = []
    for idx in range(8):
        col = idx % 4; row = idx // 4
        x = 60 + col * (260 + 36); y = 70 + row * (195 + 30)
        cards.append(image_card("a%05d" % (idx + 1), x, y, att, w=260, h=195))
    return cards

def layout_B(up):
    cards = []
    for idx in range(8):
        col = idx % 4; row = idx // 4
        att = layout_attachment(up, "img%02d" % (idx + 1))
        x = 60 + col * (260 + 36); y = 70 + row * (195 + 30)
        cards.append(image_card("b%05d" % (idx + 1), x, y, att, w=260, h=195))
    # filler text rows below so board is taller than viewport (allows real vertical pan)
    for r in range(6):
        for c in range(4):
            idx = r * 4 + c
            cards.append(text_card("bt%05d" % (idx + 1), 60 + c * 296, 70 + (r + 2) * 225, 100 + idx))
    return cards

def layout_C(up):
    cards = []
    for idx in range(8):
        col = idx % 4; row = idx // 4
        att = layout_attachment(up, "img%02d" % (idx + 1))
        x = 60 + col * (260 + 36); y = 70 + row * (195 + 30)
        cards.append(image_card("c%05d" % (idx + 1), x, y, att, w=260, h=195))
    for r in range(6):
        for c in range(4):
            idx = r * 4 + c
            cards.append(text_card("ct%05d" % (idx + 1), 60 + c * 296, 70 + (r + 2) * 225, 200 + idx))
    return cards

def layout_D(up):
    # 8 cards sharing img01 (normal covers) + 2 extreme-ratio cards (portrait / long) with real fallback eye button
    att = layout_attachment(up, "img01")
    cards = []
    for idx in range(8):
        col = idx % 4; row = idx // 4
        cards.append(image_card("d%05d" % (idx + 1), 60 + col * 296, 70 + row * 225, att, w=260, h=195))
    # long image narrow card (not auto-detail: backend enforces w/h = display ratio 0.2; 140x700 -> area 98000 < 117600, short 140 < 200; extreme ratio -> visible fallback eye)
    la = layout_attachment(up, "long"); la = dict(la)
    la["width"] = 1200; la["height"] = 6000
    cards.append(image_card("d_long", 60, 70 + 2 * 225, la, w=140, h=700))
    pa = layout_attachment(up, "portrait"); pa = dict(pa)
    pa["width"] = 2000; pa["height"] = 3000
    cards.append(image_card("d_portrait", 380, 70 + 2 * 225, pa, w=120, h=180))
    return cards

DEMO_READY_JS = """(expected) => {
  const rows = [];
  let ready = 0, found = 0;
  for (const id of expected) {
    const e = document.querySelector('[data-im="card"][data-card-id="'+id+'"]');
    if (!e) { rows.push({id, mounted:false}); continue; }
    found++;
    const img = e.querySelector('img[data-im="card-cover-img"], img[data-im="card-image-detail-img"]');
    const ok = !!(img && img.complete && img.naturalWidth > 0 && img.naturalHeight > 0);
    const src = img ? (img.currentSrc || img.src || '') : '';
    if (ok && src.indexOf('blob:') === 0) ready++;
    rows.push({id, mounted:true, ready:ok && src.indexOf('blob:') === 0, hasCover:!!e.querySelector('img[data-im="card-cover-img"]'), hasDetail:!!e.querySelector('img[data-im="card-image-detail-img"]'), naturalWidth: img?img.naturalWidth:0, naturalHeight: img?img.naturalHeight:0, state: e.getAttribute('data-card-state')||'', srcKind: src.indexOf('blob:')===0?'blob':(src?'other':'none')});
  }
  return {found, ready, rows};
}"""

def wait_ready(page, expected_ids, timeout_ms=30000):
    t0 = time.time(); deadline = t0 + timeout_ms / 1000.0; last = None
    while time.time() < deadline:
        try:
            d = page.evaluate(DEMO_READY_JS, expected_ids)
            last = d
            if d["found"] == len(expected_ids) and d["ready"] == len(expected_ids):
                wait_frames(page, 2)
                return {"ok": True, "sinceMs": round((time.time() - t0) * 1000.0, 2), "rows": d["rows"]}
        except Exception as ex:
            last = {"error": str(ex)[:160]}
        time.sleep(0.015)
    return {"ok": False, "sinceMs": round((time.time() - t0) * 1000.0, 2), "rows": (last or {}).get("rows", []), "last": last}

def wait_quiet_network(browser, t_start, *, quiet_s=0.45, min_s=0.25, max_s=8.0):
    """Wait until no new content/verify/metadata request event for quiet_s (bounded)."""
    t0 = time.time(); last_n = len(events_since(browser.network, t_start)); changed_at = time.time()
    while time.time() - t0 < max_s:
        evs = events_since(browser.network, t_start)
        n = len([e for e in evs if e.get("kind") in ("content", "verify", "metadata", "mutation", "board")])
        if n != last_n: last_n = n; changed_at = time.time()
        if time.time() - t0 >= min_s and time.time() - changed_at >= quiet_s:
            break
        time.sleep(0.03)
    return round((time.time() - t_start) * 1000.0, 2)

def fresh_open(browser, backend, board_id, cards, expected_ids, *, timeout_ms=30000):
    """Write state, navigate (fresh JS realm), enter interactive, wait until every expected image decoded."""
    wr = write_state(backend, board_id, cards, note="open")
    reset_state = get_board_state(backend, board_id)
    reset_digest = state_business_digest(reset_state)
    ent = browser.open_board(board_id, 0)
    img = wait_ready(browser.page, expected_ids, timeout_ms=timeout_ms)
    t_ready = time.time()
    net0 = wait_quiet_network(browser, ent["t_nav"])
    evs = events_since(browser.network, ent["t_nav"])
    return {"t_nav0": ent["t_nav"], "t_click": ent["t_click"], "t_board": ent["t_board"], "t_ready": t_ready, "images": img,
            "openToReadyMs": round((t_ready - ent["t_click"]) * 1000.0, 2), "navToReadyMs": round((t_ready - ent["t_nav"]) * 1000.0, 2), "net": summarize_events(evs), "events": evs,
            "afterResetSeq": reset_state.get("seq"), "afterResetDigest": reset_digest}

def view_obj(browser):
    return browser.surface_view()

def end_state_check(backend, board_id, r):
    st = get_board_state(backend, board_id)
    dig = state_business_digest(st)
    return {"seq": st.get("seq"), "digestSha256": dig["sha256"], "counts": dig["counts"], "afterResetSeq": r.get("afterResetSeq"),
            "noExtraBoardWrite": st.get("seq") == r.get("afterResetSeq"), "sameBusinessStateAsReset": dig["sha256"] == (r.get("afterResetDigest") or {}).get("sha256")}

def lite_evidence_for(browser, cards):
    try:
        js = (P3B_SCRIPTS / "phase3b_f_observer_cards.js").read_text(encoding="utf-8")
        sv = browser.surface_view()
        vp = {"x": sv["left"], "y": sv["top"], "w": sv["width"], "h": sv["height"]}
        # observer_cards.js reads args.transform.tx / ty; our richer color probe reads tr.x / tr.y. Provide both.
        tr = {"tx": sv["tx"], "ty": sv["ty"], "x": sv["tx"], "y": sv["ty"], "scale": sv["scale"]}
        base = browser.page.evaluate(js, {"cards": cards, "transform": tr, "viewport": vp}) or {}
        colors = browser.page.evaluate("""(args) => {
          const c=document.querySelector('canvas[data-im="board-lite-canvas"]'); if(!c) return {};
          const ctx=c.getContext('2d'); let img; try { img=ctx.getImageData(0,0,c.width,c.height); } catch(e) { return {error:String(e)}; }
          const d=img.data, cr=c.getBoundingClientRect(), vp=args.vp, tr=args.tr, s=tr.scale, sx=c.width/cr.width, sy=c.height/cr.height;
          const out={};
          for (const card of args.cards) {
            if (!card || card.kind!=='file') continue;
            const left=vp.x+tr.x+card.x*s, top=vp.y+tr.y+card.y*s;
            const x0=Math.max(left, vp.x, cr.x), y0=Math.max(top, vp.y, cr.y), x1=Math.min(left+card.w*s, vp.x+vp.w, cr.x+cr.width), y1=Math.min(top+card.h*s, vp.y+vp.h, cr.y+cr.height);
            if (x1<=x0 || y1<=y0) continue;
            const iy0 = y0 + (y1-y0)*0.20, iy1 = y1 - (y1-y0)*0.14;
            let seen=new Set(), sampled=0;
            const px0=Math.max(0,Math.floor((x0-cr.x+(x1-x0)*0.08)*sx)), px1=Math.min(c.width,Math.ceil((x1-cr.x-(x1-x0)*0.08)*sx));
            const py0=Math.max(0,Math.floor((iy0-cr.y)*sy)), py1=Math.min(c.height,Math.ceil((iy1-cr.y)*sy));
            const step=Math.max(1, Math.floor(Math.sqrt(Math.max(1,(px1-px0)*(py1-py0))/4000)));
            for(let y=py0;y<py1;y+=step) for(let x=px0;x<px1;x+=step){ const i=(y*c.width+x)*4; sampled++; if(d[i+3]>0) seen.add(((d[i]>>4)<<8)|((d[i+1]>>4)<<4)|(d[i+2]>>4)); }
            out[card.id]={sampled, distinctColors:seen.size};
          }
          return out;
        }""", {"cards": cards, "vp": vp, "tr": tr})
        base["imageColorEvidence"] = colors
        base["paintedImageIds"] = [cid for cid, v in (colors or {}).items() if isinstance(v, dict) and v.get("distinctColors", 0) >= 8]
        return base
    except Exception as ex:
        return {"error": str(ex)[:220]}

def sample_A(browser, backend, board_id, up, *, version, warmup, round_no, order_index):
    cards = layout_A(up); expected = [c["id"] for c in cards]
    s = {"orderIndex": order_index, "scenario": "A", "version": version, "warmup": warmup, "round": round_no, "startedAt": now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    try:
        r = fresh_open(browser, backend, board_id, cards, expected)
        st = get_board_state(backend, board_id)
        dig = state_business_digest(st)
        sm = browser.card_imgs()
        end = end_state_check(backend, board_id, r)
        s["steps"] = {"initial": {"openToReadyMs": r["openToReadyMs"], "navToReadyMs": r["navToReadyMs"], "imagesOk": r["images"]["ok"], "images": r["images"]["rows"], "network": r["net"], "mounted": len(sm), "stateDigest": dig, "stateSeqBefore": r["afterResetSeq"], "stateSeqAfter": st.get("seq"), "noExtraBoardWrite": end["noExtraBoardWrite"], "sameBusinessStateAsReset": end["sameBusinessStateAsReset"]}}
        s["timings"] = {"allVisibleImagesReadyMs": r["openToReadyMs"]}
        s["memory"] = snapshot_memory(browser, "A-initial")
        s["network"] = r["net"]
        s["evidence"] = {"contentEvents": [e for e in r["events"] if e.get("kind") in ("content", "verify", "metadata")], "stateDigest": dig, "expected": expected, "layout": "8 cards (260x195) all referencing img01, 4x2 grid, all visible"}
        if not r["images"]["ok"]: s["invalidReasons"].append("images-not-all-ready")
        if len(sm) != 8: s["invalidReasons"].append("mounted-count-%d" % len(sm))
        if r["net"]["failedRequests"]: s["invalidReasons"].append("failed-requests-%d" % r["net"]["failedRequests"])
        if any((row.get("srcKind") != "blob") for row in r["images"]["rows"]): s["invalidReasons"].append("non-blob-src")
        if not end["noExtraBoardWrite"]: s["invalidReasons"].append("extra-board-write:%s->%s" % (r["afterResetSeq"], st.get("seq")))
        if not end["sameBusinessStateAsReset"]: s["invalidReasons"].append("board-state-changed-during-sample")
        s["boardState"] = end
        s["valid"] = not s["invalidReasons"]
    except Exception as ex:
        import traceback as _tb; s["errors"].append(str(ex)[:400]); s["traceback"] = _tb.format_exc()[-1500:]
    s["finishedAt"] = now_iso()
    return s

def sample_D(browser, backend, board_id, up, *, version="T", round_no=0):
    cards = layout_D(up)
    # expected initially: 8 shared normal covers + long + portrait covers (portrait 120x180 ratio 0.667 not extreme; uses normal cover)
    expected = [c["id"] for c in cards]
    s = {"orderIndex": -1, "scenario": "D", "version": version, "warmup": False, "round": round_no, "startedAt": now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    try:
        r = fresh_open(browser, backend, board_id, cards, expected)
        s["steps"] = {"initial": {"openToReadyMs": r["openToReadyMs"], "imagesOk": r["images"]["ok"], "network": r["net"]}}
        t_open_all = time.time()
        # find long card's toggle button and click (real UI)
        def toggle_visible(cid):
            return browser.page.evaluate("""(cid) => { const e=document.querySelector('[data-im="card"][data-card-id="'+cid+'"] [data-im="card-image-detail-toggle"]'); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2, expanded:e.getAttribute('aria-expanded')}; }""", cid)
        def click_toggle(cid, glyph=None):
            pos = toggle_visible(cid)
            if not pos: raise RuntimeError("no detail toggle for " + cid)
            browser.page.mouse.click(pos["x"], pos["y"])
            return pos
        def wait_detail_state(cid, timeout_ms=15000):
            t0 = time.time()
            while (time.time() - t0) * 1000 < timeout_ms:
                d = browser.page.evaluate("""(cid) => { const host=document.querySelector('[data-im="card"][data-card-id="'+cid+'"] [data-im="card-image-detail-host"]'); if(!host) return {open:false}; const img=host.querySelector('img[data-im="card-image-detail-img"]'); const st=host.querySelector('[data-im="card-image-detail"]'); return {open:true, ready: !!(img && img.complete && img.naturalWidth>0), src: img ? (img.currentSrc||img.src||'') : '', naturalWidth: img?img.naturalWidth:0, naturalHeight: img?img.naturalHeight:0, state: st ? st.getAttribute('data-image-state') : '', shape: host.querySelector('[data-im="card-image-detail-shape"]') ? host.querySelector('[data-im="card-image-detail-shape"]').innerText : ''}; }""", cid)
                if d.get("open") and d.get("ready"): return d
                time.sleep(0.02)
            return d if 'd' in locals() else {"open": False, "timeout": True}
        # detail on LONG image (extreme ratio; fallback eye)
        t_click = time.time(); click_toggle("d_long")
        dd = wait_detail_state("d_long")
        t_detail_ready = time.time()
        net_d = wait_quiet_network(browser, t_open_all)
        ev1 = events_since(browser.network, t_open_all)
        s["steps"]["detailOpen1"] = {"detail": dd, "readyMsFromClick": round((t_detail_ready - t_click) * 1000.0, 2), "network": summarize_events(ev1), "events": [e for e in ev1 if e.get("kind") in ("content", "verify", "metadata")]}
        # close detail (same toggle)
        click_toggle("d_long")
        closed = browser.page.evaluate("""(cid) => !document.querySelector('[data-im="card"][data-card-id="'+cid+'"] [data-im="card-image-detail-host"]')""", "d_long")
        wait_quiet_network(browser, t_detail_ready)
        t_close = time.time()
        closed_imgs = wait_ready(browser.page, expected, timeout_ms=8000)
        ev2 = events_since(browser.network, t_detail_ready)
        s["steps"]["detailClose"] = {"closed": closed, "coverImagesReady": closed_imgs["ok"], "network": summarize_events(ev2), "events": [e for e in ev2 if e.get("kind") in ("content", "verify", "metadata")]}
        # reopen detail
        t_click2 = time.time(); click_toggle("d_long")
        dd2 = wait_detail_state("d_long")
        t_detail2 = time.time()
        wait_quiet_network(browser, t_close)
        ev3 = events_since(browser.network, t_close)
        s["steps"]["detailOpen2"] = {"detail": dd2, "readyMsFromClick": round((t_detail2 - t_click2) * 1000.0, 2), "network": summarize_events(ev3), "events": [e for e in ev3 if e.get("kind") in ("content", "verify", "metadata")]}
        # restore normal display (close again)
        click_toggle("d_long")
        closed2 = browser.page.evaluate("""(cid) => !document.querySelector('[data-im="card"][data-card-id="'+cid+'"] [data-im="card-image-detail-host"]')""", "d_long")
        restored = wait_ready(browser.page, expected, timeout_ms=8000)
        ev4 = events_since(browser.network, t_detail2)
        s["steps"]["restore"] = {"closed": closed2, "coverImagesReady": restored["ok"], "network": summarize_events(ev4)}
        all_ev = events_since(browser.network, t_open_all)
        total = summarize_events(events_since(browser.network, r["t_nav0"]))
        s["network"] = total
        s["timings"] = {"allVisibleImagesReadyMs": r["openToReadyMs"], "detailReadyMs1": s["steps"]["detailOpen1"]["readyMsFromClick"], "detailReadyMs2": s["steps"]["detailOpen2"]["readyMsFromClick"]}
        s["memory"] = snapshot_memory(browser, "D-final")
        # validations
        if not r["images"]["ok"]: s["invalidReasons"].append("initial-images-not-ready")
        for nm, dd_ in [("open1", dd), ("open2", dd2)]:
            if not (dd_.get("open") and dd_.get("ready") and dd_.get("naturalWidth") == 1200 and dd_.get("naturalHeight") == 6000): s["invalidReasons"].append("detail-not-fullres:" + nm)
        if total["failedRequests"]: s["invalidReasons"].append("failed-requests-%d" % total["failedRequests"])
        end = end_state_check(backend, board_id, r)
        s["boardState"] = end
        s["evidence"] = {"expected": expected, "layout": "8 shared covers (img01) + d_long (1200x6000 PNG) + d_portrait (2000x3000 JPEG); detail is toggled via real fallback eye button for extreme-ratio d_long", "stateDigestAfter": state_business_digest(get_board_state(backend, board_id))}
        if not end["noExtraBoardWrite"]: s["invalidReasons"].append("extra-board-write:%s->%s" % (r["afterResetSeq"], end["seq"]))
        if not end["sameBusinessStateAsReset"]: s["invalidReasons"].append("board-state-changed-during-sample")
        s["valid"] = not s["invalidReasons"]
    except Exception as ex:
        import traceback as _tb; s["errors"].append(str(ex)[:400]); s["traceback"] = _tb.format_exc()[-1500:]
    s["finishedAt"] = now_iso()
    return s

def sample_B(browser, backend, board_id, up, *, version, warmup, round_no, order_index):
    cards = layout_B(up); expected = [c["id"] for c in cards if c["kind"] == "file"][:8]
    row1 = expected[:4]; row2 = expected[4:]
    s = {"orderIndex": order_index, "scenario": "B", "version": version, "warmup": warmup, "round": round_no, "startedAt": now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    try:
        r = fresh_open(browser, backend, board_id, cards, expected)
        s["steps"] = {"initial": {"openToReadyMs": r["openToReadyMs"], "imagesOk": r["images"]["ok"], "network": r["net"], "mounted": [c["id"] for c in browser.dom_cards()]}}
        t_initial = time.time()
        # find blank pan start: inside viewport blank area above/between? Use viewport point at right-bottom blank; detect via elementFromPoint
        def blank_point():
            return browser.page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); for (const fy of [0.9, 0.85, 0.1, 0.15, 0.5]) for (const fx of [0.9, 0.8, 0.1, 0.5]) { const x=r.left+r.width*fx, y=r.top+r.height*fy; const e=document.elementFromPoint(x,y); if (e && e.classList && (e.classList.contains('board-viewport')||e.classList.contains('board-surface')||e.classList.contains('board-lite-layer'))) return {x,y,fx,fy}; } return null; }""")
        pan_start = blank_point()
        if not pan_start: raise RuntimeError("no blank pan point")
        # Real mouse pan: drag upward to move content up (view down) by 700 CSS px. Use slow steps so culling settles.
        # Wait: the production pan distance equals pointer delta (world = screen / scale).
        pan_wall = mouse_pan(browser.page, pan_start, 0, -700, steps=16, step_ms=16)
        # wait until cards unmounted and pipeline quiet
        deadline = time.time() + 6.0; after_mount = None
        while time.time() < deadline:
            after_mount = [c["id"] for c in browser.dom_cards()]
            if not any(i in after_mount for i in row1): break
            time.sleep(0.05)
        t_pan_done = time.time()
        wait_frames(browser.page, 3)
        wait_quiet_network(browser, t_initial)
        view_after = view_obj(browser)
        lite_after = lite_evidence_for(browser, cards)
        pan_ev = events_since(browser.network, t_initial)
        s["steps"]["panAway"] = {"panStart": pan_start, "driverWallMs": pan_wall, "mounted": after_mount, "row1Unmounted": not any(i in after_mount for i in row1), "row2StillMounted": all(i in after_mount for i in row2), "view": view_after, "lite": {"paintedCount": lite_after.get("paintedCount"), "paintedIds": (lite_after.get("paintedIds") or [])[:20]}, "network": summarize_events(pan_ev), "events": [e for e in pan_ev if e.get("kind") in ("content", "verify", "metadata")]}
        if not s["steps"]["panAway"]["row1Unmounted"]: s["invalidReasons"].append("row1-not-unmounted")
        if not s["steps"]["panAway"]["row2StillMounted"]: s["invalidReasons"].append("row2-not-retained")
        # pause to let any post-unmount grace settle (not timed)
        browser.page.wait_for_timeout(350)
        # Return: drag downward back by +700 (start from same blank point)
        t_return = time.time()
        pan_back_wall = mouse_pan(browser.page, pan_start, 0, 700, steps=16, step_ms=16)
        # wait for all 8 images decoded again (row1 remounted)
        img_return = wait_ready(browser.page, expected, timeout_ms=30000)
        t_ready_return = time.time()
        wait_frames(browser.page, 2)
        wait_quiet_network(browser, t_return)
        ret_ev = events_since(browser.network, t_return)
        s["steps"]["return"] = {"driverWallMs": pan_back_wall, "imagesOk": img_return["ok"], "readyMsFromPanStart": round((t_ready_return - t_return) * 1000.0, 2), "readyMsFromInputEnd": img_return["sinceMs"], "images": img_return["rows"], "view": view_obj(browser), "mounted": [c["id"] for c in browser.dom_cards()], "network": summarize_events(ret_ev), "events": [e for e in ret_ev if e.get("kind") in ("content", "verify", "metadata")]}
        total = summarize_events(events_since(browser.network, r["t_nav0"]))
        s["network"] = total
        s["extraFullContentReadsAfterReturn"] = s["steps"]["return"]["network"]["fullContentReads"]
        s["memory"] = snapshot_memory(browser, "B-final")
        s["timings"] = {"allVisibleImagesReadyMs": r["openToReadyMs"], "returnImagesReadyMs": s["steps"]["return"]["readyMsFromPanStart"], "returnImagesReadyFromInputEndMs": s["steps"]["return"]["readyMsFromInputEnd"]}
        if not img_return["ok"]: s["invalidReasons"].append("return-images-not-ready")
        if not all(i in s["steps"]["return"]["mounted"] for i in expected): s["invalidReasons"].append("return-mounted-%d" % len(s["steps"]["return"]["mounted"]))
        if total["failedRequests"]: s["invalidReasons"].append("failed-requests-%d" % total["failedRequests"])
        # state unchanged (business digest vs fixture)
        st = get_board_state(backend, board_id)
        end = end_state_check(backend, board_id, r)
        s["boardState"] = end
        if not end["noExtraBoardWrite"]: s["invalidReasons"].append("extra-board-write:%s->%s" % (r["afterResetSeq"], end["seq"]))
        if not end["sameBusinessStateAsReset"]: s["invalidReasons"].append("board-state-changed-during-sample")
        s["evidence"] = {"expected": expected, "row1": row1, "row2": row2, "stateDigestAfter": state_business_digest(st), "layout": "8 distinct images 260x195 rows y=70 and y=295; text filler rows y=520.. for panning; real pointer pan up 700 css px then down 700 px"}
        s["valid"] = not s["invalidReasons"]
    except Exception as ex:
        import traceback as _tb; s["errors"].append(str(ex)[:400]); s["traceback"] = _tb.format_exc()[-1500:]
    s["finishedAt"] = now_iso()
    return s

def sample_C(browser, backend, board_id, up, *, version, warmup, round_no, order_index):
    cards = layout_C(up); expected = [c["id"] for c in cards if c["kind"] == "file"][:8]
    s = {"orderIndex": order_index, "scenario": "C", "version": version, "warmup": warmup, "round": round_no, "startedAt": now_iso(), "valid": False, "invalidReasons": [], "errors": []}
    try:
        r = fresh_open(browser, backend, board_id, cards, expected)
        t0 = time.time()
        s["steps"] = {"initial": {"openToReadyMs": r["openToReadyMs"], "imagesOk": r["images"]["ok"], "network": r["net"], "view": view_obj(browser)}}
        # real wheel anchor: center of viewport? place pointer on blank gap above content; else center
        def wheel_anchor():
            return browser.page.evaluate("""() => { const vp=document.querySelector('.board-viewport'); const r=vp.getBoundingClientRect(); const x=r.left+r.width*0.5; const y=r.top+r.height*0.5; return {x,y}; }""")
        anchor = wheel_anchor()
        browser.page.mouse.move(anchor["x"], anchor["y"])
        def wheel_zoom_to(target_scale, max_steps=60, delta_per=120, direction=None):
            """Real mouse.wheel events (deltaY positive = zoom out) until measured scale near target."""
            for k in range(max_steps):
                sv = browser.surface_view(); cur = sv["scale"] if sv else 1.0
                if abs(cur - target_scale) / target_scale <= (0.035 if target_scale < 0.5 else 0.01): return cur, k
                # compute needed delta: factor = target/cur; factor = exp(-delta*0.0015) -> delta = -ln(factor)/0.0015
                delta = -math.log(target_scale / cur) / 0.0015
                # send in chunks of up to 360 to behave like real wheel gestures
                chunk = max(-360.0, min(360.0, delta))
                if abs(delta) < 1.0: break
                browser.page.mouse.wheel(0, chunk)
                browser.page.wait_for_timeout(45)
            sv = browser.surface_view(); return (sv["scale"] if sv else None), max_steps
        def settle_lite():
            wait_frames(browser.page, 3)
            deadline = time.time() + 7.0
            while time.time() < deadline:
                le = lite_evidence_for(browser, cards)
                if len(le.get('paintedImageIds') or []) >= 8: break
                time.sleep(0.05)
            wait_frames(browser.page, 2)
            return lite_evidence_for(browser, cards)
        def stage_out(name, t_start):
            lite = settle_lite()
            t_img_ready = time.time()
            wait_quiet_network(browser, t_start)
            sv = view_obj(browser); pix = browser.lite_info(); mounted = [c['id'] for c in browser.dom_cards()]
            ev = events_since(browser.network, t_start)
            st = {'view': sv, 'mounted': mounted, 'mountedImageIds': [i for i in mounted if i in expected],
                  'litePaintedCount': lite.get('paintedCount'), 'litePaintedIds': (lite.get('paintedIds') or [])[:12],
                  'liteImagePaintedIds': lite.get('paintedImageIds') or [], 'liteImageColorEvidence': lite.get('imageColorEvidence'),
                  'liteCanvasPixels': {'sampled': pix.get('sampled'), 'nonzero': pix.get('nonzero'), 'opaque': pix.get('opaque'), 'uniqueQuantizedColors': pix.get('uniqueQuantizedColors'), 'canvasWidth': pix.get('width'), 'canvasHeight': pix.get('height'), 'present': pix.get('present')},
                  'network': summarize_events(ev), 'events': [e for e in ev if e.get('kind') in ('content', 'verify', 'metadata')],
                  'readyMsFromWheelStart': round((t_img_ready - t_start) * 1000.0, 2), 'elapsedMsIncludingQuietWait': round((time.time() - t_start) * 1000.0, 2)}
            s['steps'][name] = st
            return st
        def stage_in(name, t_start, expected_ids):
            wr = wait_ready(browser.page, expected_ids, timeout_ms=25000)
            t_img_ready = time.time()
            wait_frames(browser.page, 2)
            wait_quiet_network(browser, t_start)
            sv = view_obj(browser); mounted = [c['id'] for c in browser.dom_cards()]
            ev = events_since(browser.network, t_start)
            st = {'view': sv, 'mounted': mounted, 'mountedImageIds': [i for i in mounted if i in expected],
                  'imagesReadyOk': wr['ok'], 'images': wr['rows'], 'network': summarize_events(ev), 'events': [e for e in ev if e.get('kind') in ('content', 'verify', 'metadata')],
                  'readyMsFromWheelStart': round((t_img_ready - t_start) * 1000.0, 2), 'elapsedMsIncludingQuietWait': round((time.time() - t_start) * 1000.0, 2)}
            s['steps'][name] = st
            return st
        # zoom out 1
        t1 = time.time(); sc1, k1 = wheel_zoom_to(0.29); t1_end = time.time(); st1 = stage_out('zoomOut1', t1)
        # zoom in 1
        t2 = time.time(); sc2, k2 = wheel_zoom_to(1.0); t2_end = time.time(); st2 = stage_in('zoomIn1', t2, expected)
        # zoom out 2
        t3 = time.time(); sc3, k3 = wheel_zoom_to(0.29); t3_end = time.time(); st3 = stage_out('zoomOut2', t3)
        # zoom in 2
        t4 = time.time(); sc4, k4 = wheel_zoom_to(1.0); t4_end = time.time(); st4 = stage_in('zoomIn2', t4, expected)
        # verify images after final zoom-in
        final_imgs = wait_ready(browser.page, expected, timeout_ms=20000)
        total = summarize_events(events_since(browser.network, r["t_nav0"]))
        s["network"] = total
        s["cumulativeFullContentReads"] = total["fullContentReads"]
        s["cumulativeContentBytes"] = total["contentBytes"]
        s["finalImagesReady"] = final_imgs["ok"]
        s["memory"] = snapshot_memory(browser, "C-final")
        end = end_state_check(backend, board_id, r)
        s["boardState"] = end
        if not end["noExtraBoardWrite"]: s["invalidReasons"].append("extra-board-write:%s->%s" % (r["afterResetSeq"], end["seq"]))
        if not end["sameBusinessStateAsReset"]: s["invalidReasons"].append("board-state-changed-during-sample")
        s["timings"] = {"allVisibleImagesReadyMs": r["openToReadyMs"], "zoomOut1LiteReadyMs": st1["readyMsFromWheelStart"], "zoomIn1ImagesReadyMs": st2["readyMsFromWheelStart"], "zoomOut2LiteReadyMs": st3["readyMsFromWheelStart"], "zoomReturnReadyMs": st4["readyMsFromWheelStart"], "finalImagesReadyMs": round(final_imgs["sinceMs"], 2), "wheelDispatchMs": {"out1": round((t1_end - t1) * 1000.0, 2), "in1": round((t2_end - t2) * 1000.0, 2), "out2": round((t3_end - t3) * 1000.0, 2), "in2": round((t4_end - t4) * 1000.0, 2)}}
        s["evidence"] = {"expected": expected, "wheelAnchor": anchor, "scales": {"out1": st1["view"]["scale"] if st1.get("view") else None, "in1": st2["view"]["scale"] if st2.get("view") else None, "out2": st3["view"]["scale"] if st3.get("view") else None, "in2": st4["view"]["scale"] if st4.get("view") else None}, "stateDigestAfter": state_business_digest(get_board_state(backend, board_id)), "layout": "8 distinct images 260x195 rows 1-2 + text filler; real wheel to ~29% then 100% twice"}
        # validity checks
        for nm, st in [("out1", st1), ("out2", st3)]:
            if not st.get("view") or st["view"]["scale"] > 0.45: s["invalidReasons"].append("zoom-out-not-in-lite:%s:%s" % (nm, st.get("view", {}).get("scale") if st.get("view") else None))
            if len(st.get("liteImagePaintedIds") or []) < 8: s["invalidReasons"].append("lite-image-painted:%s:%s" % (nm, st.get("liteImagePaintedIds")))
            px = st.get("liteCanvasPixels") or {}
            if not (px.get("nonzero") or 0) > 0 or not (px.get("uniqueQuantizedColors") or 0) >= 4: s["invalidReasons"].append("lite-canvas-not-painted-with-colors:%s:%s/%s" % (nm, px.get("nonzero"), px.get("uniqueQuantizedColors")))
            # lite phase must not mount full DOM cards (all image cards unmounted at 0.29)
            if st.get("mountedImageIds"): s["invalidReasons"].append("lite-still-mounted-full:%s:%s" % (nm, st.get("mountedImageIds")))
        # B baseline round-trip count vs T target: recorded raw; target check in summary only.
        for nm, st in [("in1", st2), ("in2", st4)]:
            if not st.get("view") or st["view"]["scale"] < 0.55: s["invalidReasons"].append("zoom-in-not-full:%s:%s" % (nm, st.get("view", {}).get("scale") if st.get("view") else None))
            if not all(i in (st.get("mounted") or []) for i in expected): s["invalidReasons"].append("zoom-in-mounted:%s:%d" % (nm, len(st.get("mountedImageIds") or [])))
        if not final_imgs["ok"]: s["invalidReasons"].append("final-images-not-ready")
        if total["failedRequests"]: s["invalidReasons"].append("failed-requests-%d" % total["failedRequests"])
        s["valid"] = not s["invalidReasons"]
    except Exception as ex:
        import traceback as _tb; s["errors"].append(str(ex)[:400]); s["traceback"] = _tb.format_exc()[-1500:]
    s["finishedAt"] = now_iso()
    return s

def formal_schedule():
    """B warm, T warm, B1, T1, T2, B2, B3, T3 per scenario; scenario D after. Excludes warmups from summary."""
    out = []
    per = [("B", True, 0), ("T", True, 0), ("B", False, 1), ("T", False, 1), ("T", False, 2), ("B", False, 2), ("B", False, 3), ("T", False, 3)]
    for sc in ("A", "B", "C"):
        for v, warm, rnd in per:
            out.append({"scenario": sc, "version": v, "warmup": warm, "round": rnd})
    return out

def summarize(raw):
    out = {"generatedAt": now_iso(), "samples": {}, "warmups": {}, "D": {}, "n": {}}
    for sc in ("A", "B", "C"):
        for v in ("B", "T"):
            rows = [s for s in raw["samples"] if s.get("scenario") == sc and s.get("version") == v and not s.get("warmup") and s.get("valid")]
            warm = [s for s in raw["samples"] if s.get("scenario") == sc and s.get("version") == v and s.get("warmup")]
            def med(vals):
                vals = [x for x in vals if isinstance(x, (int, float))]
                return round(statistics.median(vals), 3) if vals else None
            if sc == "A":
                def getm(s):
                    st = s.get("steps", {}).get("initial", {})
                    return {"fullContentReads": st.get("network", {}).get("fullContentReads"), "contentBytes": st.get("network", {}).get("contentBytes"), "openToReadyMs": st.get("openToReadyMs"), "verifyReads": st.get("network", {}).get("verifyReads"), "metadataReads": st.get("network", {}).get("metadataReads"), "cancelled": st.get("network", {}).get("cancelledRequests"), "failed": st.get("network", {}).get("failedRequests")}
            elif sc == "B":
                def getm(s):
                    st = s.get("steps", {})
                    return {"fullContentReads": s.get("network", {}).get("fullContentReads"), "contentBytes": s.get("network", {}).get("contentBytes"), "extraFullReads": s.get("extraFullContentReadsAfterReturn"), "returnReadyMs": s.get("timings", {}).get("returnImagesReadyMs"), "openToReadyMs": s.get("timings", {}).get("allVisibleImagesReadyMs"), "verifyReads": s.get("network", {}).get("verifyReads"), "metadataReads": s.get("network", {}).get("metadataReads"), "cancelled": s.get("network", {}).get("cancelledRequests"), "failed": s.get("network", {}).get("failedRequests")}
            else:
                def getm(s):
                    return {"fullContentReads": s.get("cumulativeFullContentReads"), "contentBytes": s.get("cumulativeContentBytes"), "openToReadyMs": s.get("timings", {}).get("allVisibleImagesReadyMs"), "zoomReturnReadyMs": s.get("timings", {}).get("zoomReturnReadyMs"), "verifyReads": s.get("network", {}).get("verifyReads"), "metadataReads": s.get("network", {}).get("metadataReads"), "cancelled": s.get("network", {}).get("cancelledRequests"), "failed": s.get("network", {}).get("failedRequests")}
            vals = [getm(s) for s in rows]
            out["samples"]["%s-%s" % (sc, v)] = {"raw": vals, "medians": {k: med([x.get(k) for x in vals]) for k in (vals[0].keys() if vals else [])}}
            out["warmups"]["%s-%s" % (sc, v)] = [getm(s) for s in warm]
            out["n"]["%s-%s" % (sc, v)] = {"formalValid": len(rows), "warmupValid": len([w for w in warm if w.get("valid")]), "formalAll": len([s for s in raw["samples"] if s.get("scenario") == sc and s.get("version") == v and not s.get("warmup")])}
    ds = [s for s in raw["samples"] if s.get("scenario") == "D"]
    out["D"] = [{"version": s.get("version"), "valid": s.get("valid"), "invalidReasons": s.get("invalidReasons"), "timings": s.get("timings"), "network": s.get("network"), "detail1": s.get("steps", {}).get("detailOpen1", {}).get("network"), "detail2": s.get("steps", {}).get("detailOpen2", {}).get("network")} for s in ds]
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("smoke", "formal"), default="smoke")
    ap.add_argument("--dist-b", default=r"D:\qio-dev\QIO_Phase4A1_Acceptance\build\dist-B")
    ap.add_argument("--dist-t", default=r"D:\qio-dev\QIO_Phase4A1_Acceptance\build\dist-T")
    ap.add_argument("--backend-src", default=str(ROOT / "backend" / "src"))
    ap.add_argument("--backend-python", default=BACKEND_PY)
    ap.add_argument("--out", required=True)
    ap.add_argument("--scenarios", default="A,B,C")
    ap.add_argument("--d-version", default="T")
    a = ap.parse_args()
    out = Path(a.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    evid = out / "run-evidence"; (evid / "runtime").mkdir(parents=True, exist_ok=True); (evid / "fixtures").mkdir(parents=True, exist_ok=True)
    # Resolve slow imports only after out/evidence dirs exist.
    global R, B, K, M
    import phase3b_f_runtime as R
    import phase3b_f_browser as B
    import phase3b_f_contract as K
    import phase3b_f_measure as M
    from playwright.sync_api import sync_playwright
    out.mkdir(parents=True, exist_ok=True)
    fixtures_dir = out / "fixtures"
    meta = {"startedAt": now_iso(), "kind": "phase4a1-real-browser-BT", "entry": "phase4a1_probe.py", "viewport": list(VIEWPORT), "dpr": DPR,
            "distB": str(Path(a.dist_b).resolve()), "distT": str(Path(a.dist_t).resolve()), "backendSrc": str(Path(a.backend_src).resolve()), "backendPy": a.backend_python,
            "browser": "Microsoft Edge Chromium headless (Playwright chromium.launch executable_path)", "dataIsolation": "isolated real uvicorn backend + temp SQLite under out/backend-data + local synthetic fixtures via real upload API", "modelProvider": "not invoked for board image rendering; no real model API used", "rawLargeFiles": "kept local under out/ only (ignored); not committed"}
    raw = {"meta": meta, "samples": [], "errors": [], "createdAt": now_iso()}
    be = srv_b = srv_t = pw = None
    try:
        R.BACKEND_PY = Path(a.backend_python) if a.backend_python else R.BACKEND_PY
        fixtures = ensure_fixtures(fixtures_dir)
        meta["fixtures"] = {"imageWidth": IMAGE_W, "imageHeight": IMAGE_H, "images": [{"key": x["key"], "file": x["file"], "bytes": x["bytes"], "sha256": x["sha256"]} for x in fixtures["images"]], "extras": [{"key": x["key"], "file": x["file"], "width": x["width"], "height": x["height"], "bytes": x["bytes"], "sha256": x["sha256"]} for x in fixtures.get("extras", [])]}
        # static origins MUST be registered before Backend is created (CORS allow-origins)
        srv_b = R.StaticServer(Path(a.dist_b).resolve(), port=0)
        srv_t = R.StaticServer(Path(a.dist_t).resolve(), port=0)
        ident_b = serve_identity(Path(a.dist_b)); ident_t = serve_identity(Path(a.dist_t))
        meta["buildIdentities"] = {"B": ident_b, "T": ident_t, "staticPortB": srv_b.srv.server_port, "staticPortT": srv_t.srv.server_port}
        if ident_b["distTreeSha256"] == ident_t["distTreeSha256"]:
            raise RuntimeError("B and T dist are identical trees; refusing to measure")
        be = R.Backend(data_dir=out / "backend-data", port=0)
        be.start(Path(a.backend_src).resolve())
        be.health and None  # Backend.start already waits for /api/health
        fake_provider = R.start_fake_provider()
        be.seed_fake(fake_provider.server_port)
        meta['onboarding'] = 'completed through isolated backend APIs with a local synthetic fake provider so no real model/network is needed'; meta['fakeProviderPort'] = fake_provider.server_port
        meta["backendPort"] = be.port; meta["backendTokenSavedTo"] = "out/run-evidence/tokens (local only, not committed)"
        up = upload_fixtures(be, fixtures_dir, fixtures, out)
        meta["uploaded"] = {k: {"attachmentId": v["attachmentId"], "name": v["name"], "size": v["size"], "width": v.get("width"), "height": v.get("height")} for k, v in up["created"].items()}
        meta["attachmentInfo"] = {k: attachment_info(be, v["attachmentId"]) for k, v in up["created"].items()}
        # discover the real topic board id through one boot of T (probe only)
        pw = sync_playwright().start()
        probe_browser = BrowserSession(pw, Path(a.dist_t), srv_t.url, be.token, be.port, out, "T")
        try:
            probe_browser.page.goto(srv_t.url + "/#/interactive", wait_until="load", timeout=30000)
            probe_browser.page.wait_for_function("()=>!!document.querySelector('[data-im=\"interactive-stage\"]') || !!document.querySelector('[role=\"dialog\"]')", timeout=30000)
            probe_browser.page.wait_for_function("()=>window.__fTransport !== undefined && window.__fCanvas !== undefined", timeout=6000)
            board_id = None
            deadline = time.time() + 15
            while time.time() < deadline and not board_id:
                try:
                    import phase3b_f_formal as F
                    board_id = F.topic_state_id(type("BP", (), {"js": lambda self=probe_browser: json.dumps(json.loads(probe_browser.page.evaluate("()=>JSON.stringify(window.__fLog||{})") or "{}"))})())
                except Exception:
                    board_id = None
                if not board_id: time.sleep(0.15)
            if not board_id:
                # fallback: request board state paths from network log directly via page
                board_id = probe_browser.page.evaluate("""() => { const log=window.__fLog||{}; const p=(log.requests||[]).filter(x=>String(x.path||'').endsWith('/state') && x.kind==='response').map(x=>x.path); for (const x of p){ const m=/^[/]api[/]interactive[/]boards[/]([^/]+)[/]state$/.exec(x); if(m && m[1]!=='board_default') return m[1]; } return null; }""")
        finally:
            probe_browser.close()
        if not board_id:
            raise RuntimeError("could not discover real topic board id from first boot")
        meta["boardId"] = board_id
        # smoke mode: one quick B + T A sample only (validity + wiring check); never counts as formal data.
        if a.mode == "smoke":
            for v, dist, srvobj in (("B", Path(a.dist_b), srv_b), ("T", Path(a.dist_t), srv_t)):
                br = BrowserSession(pw, dist, srvobj.url, be.token, be.port, out, v)
                try:
                    s = sample_A(br, be, board_id, up, version=v, warmup=True, round_no=0, order_index=0)
                    raw["samples"].append(s)
                finally:
                    br.close()
            write_json(out / "smoke.json", raw)
            print("SMOKE DONE", [(s["version"], s["valid"], s["invalidReasons"], s["errors"][:1], (s.get("steps", {}).get("initial", {}).get("network") or {}).get("fullContentReads")) for s in raw["samples"]], flush=True)
            return raw
        # formal: one BrowserSession per version, kept alive across samples; reset = fresh navigation (about:blank -> app) per sample.
        sessions = {
            "B": BrowserSession(pw, Path(a.dist_b), srv_b.url, be.token, be.port, out, "B"),
            "T": BrowserSession(pw, Path(a.dist_t), srv_t.url, be.token, be.port, out, "T"),
        }
        try:
            # optional D (T only; attached after A/B/C to keep schedule exact)
            wanted = [s.strip().upper() for s in a.scenarios.split(",") if s.strip()]
            for idx, ent in enumerate(formal_schedule()):
                if ent["scenario"] not in wanted:
                    continue
                v = ent["version"]; br = sessions[v]
                if ent["scenario"] == "A":
                    s = sample_A(br, be, board_id, up, version=v, warmup=ent["warmup"], round_no=ent["round"], order_index=idx)
                elif ent["scenario"] == "B":
                    s = sample_B(br, be, board_id, up, version=v, warmup=ent["warmup"], round_no=ent["round"], order_index=idx)
                elif ent["scenario"] == "C":
                    s = sample_C(br, be, board_id, up, version=v, warmup=ent["warmup"], round_no=ent["round"], order_index=idx)
                raw["samples"].append(s)
                write_json(out / "raw.json", raw)
                print("SAMPLE", idx, ent["scenario"], v, "warm" if ent["warmup"] else ("round%d" % ent["round"]), "valid=" + str(s["valid"]), s["invalidReasons"][:3], (s.get("errors") or [])[:1], flush=True)
            if "D" in wanted:
                br = sessions.get(a.d_version) or sessions["T"]
                sd = sample_D(br, be, board_id, up, version=a.d_version, round_no=0)
                raw["samples"].append(sd); write_json(out / "raw.json", raw)
                print("D", a.d_version, "valid=" + str(sd["valid"]), sd["invalidReasons"][:3], (sd.get("errors") or [])[:1], flush=True)
        finally:
            for br in sessions.values():
                try: br.close()
                except Exception: pass
        summary = summarize(raw)
        write_json(out / "performance-summary.json", summary)
        write_json(out / "meta.json", meta)
        print("DONE formal valid=" + str(sum(1 for s in raw["samples"] if s.get("valid"))), "total=" + str(len(raw["samples"])), flush=True)
    finally:
        try:
            if be is not None: be.stop()
        except Exception: pass
        try:
            if srv_b is not None: srv_b.stop()
        except Exception: pass
        try:
            if srv_t is not None: srv_t.stop()
        except Exception: pass
        try:
            if pw is not None: pw.stop()
        except Exception: pass
        raw["meta"]["finishedAt"] = now_iso()
        try: write_json(out / "raw.json", raw)
        except Exception: pass
    return raw

if __name__ == "__main__":
    main()
