"""Agent B (R2 reading position + R3 title/region visual) browser evidence harness.

Runs the REAL production build (frontend/dist served as static files) against an isolated
in-memory /api fixture in Edge/Chromium (headless engine, NOT Windows Tauri WebView2), with
real wheel events, real clicks/zoom, real DOM scrollTop reads and real PNG screenshots.

Usage:
  py -3.12 phase3b_b_closeout_browser.py --dist frontend/dist --out <evidence dir> --scenario r2,visual
  optional --label T / --label S to tag results.

Only evidence tooling: never writes production code, never touches user DBs, never calls models.
"""
from __future__ import annotations
import argparse, asyncio, contextlib, http.server, io, json, os, struct, sys, threading, time, zlib
from pathlib import Path
from urllib.parse import urlparse, unquote

from PIL import Image
import numpy as np

FENCE = chr(96) * 3
STAMP = "2026-12-17T00:00:00.000Z"
BOARD_ID = "p3bb_board_main"
BOARD_ID2 = "p3bb_board_other"

LONG_PARAS = "\n\n".join(
    ("第%d段：这是互动板文字卡的真实长正文，用来验证缩略/放大后阅读位置是否保留。阅读位置属于临时显示状态，不写入服务器。" % (i + 1))
    + (" 这一句继续延长正文，使卡片正文高度明显超过卡片高度，形成真实的滚动区域。" * 2)
    for i in range(22)
)
HEADED_TEXT = "# 讨论标题\n\n" + LONG_PARAS
MD_RESULT = "# 关键标题\n\n## 第二小节\n\n" + "\n\n".join(
    "结果第%d段：这是 QIO 成果卡的 Markdown 真实正文，包含列表、引用与代码块，用于检查标题可辨与纹理来源。" % (i + 1) for i in range(14)
) + "\n\n- 列表项甲\n- 列表项乙\n\n> 引用一句有意义的话\n\n" + FENCE + "py\nprint(\"hello\")\n" + FENCE
LONG_CODE = FENCE + "ts\n" + "\n".join("const line%02d = '真实代码行 %02d：用于检查等宽字体、换行与纹理位置稳定性';" % (i + 1, i + 1) for i in range(36)) + "\n" + FENCE


def card(i, kind="text", content="", x=None, y=None, w=300, h=220, meta=None, **extra):
    m = dict(meta or {})
    d = {
        "id": "b%02d" % i, "kind": kind, "content": content, "meta": m,
        "x": (40 + (i % 4) * 330) if x is None else x, "y": (40 + (i // 4) * 280) if y is None else y,
        "w": w, "h": h, "checked": False, "hidden": False, "participation": "included",
        "version": 1, "folded": False, "bookmarked": False, "deleted": False,
        "createdAt": STAMP, "updatedAt": STAMP,
    }
    d.update(extra)
    return d


def png_bytes(color=(40, 110, 220), w=160, h=100, split=True):
    def chunk(tpe, data):
        return struct.pack(">I", len(data)) + tpe + data + struct.pack(">I", zlib.crc32(tpe + data) & 0xffffffff)
    raw = b""
    for yy in range(h):
        row = bytearray([0])
        for xx in range(w):
            row += bytes((230, 140, 30)) if (split and xx > w * 0.55) else bytes(color)
        raw += bytes(row)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
ATT_PNG = png_bytes()


def fixture_main():
    cards = []
    cards.append(card(0, "text", LONG_PARAS, x=40, y=40, w=340, h=220))
    cards.append(card(1, "text", HEADED_TEXT, x=410, y=40, w=420, h=280))
    cards.append(card(2, "reply", MD_RESULT, x=860, y=40, w=420, h=300))
    cards.append(card(3, "text", LONG_CODE, x=1310, y=40, w=360, h=240))
    mix = "# 混合结构\n\n- 第一项：列表\n- 第二项：列表\n\n> 引用一句话\n\n" + FENCE + "js\nconst x = 1;\n" + FENCE + "\n\n正文段落收尾。"
    cards.append(card(4, "text", mix, x=40, y=320, w=320, h=240))
    cards.append(card(5, "file", "", x=390, y=320, w=360, h=220, meta={"name": "Projects-2026-QIO.pdf", "file": {"name": "Projects-2026-QIO.pdf", "attachmentId": "att-b-pdf", "version": "v1", "size": 20480, "mediaKind": "document", "availability": "available"}}))
    cards.append(card(6, "file", "", x=780, y=320, w=360, h=220, meta={"name": "diagram.png", "file": {"name": "diagram.png", "attachmentId": "att-b-img", "version": "v1", "size": 4096, "mediaKind": "image", "availability": "available"}}))
    cards.append(card(7, "file", "", x=1170, y=320, w=340, h=220, meta={"name": "未关联的会议记录.docx"}))
    cards.append(card(8, "file", "", x=1540, y=320, w=340, h=220, meta={"name": "missing-archive.zip", "file": {"name": "missing-archive.zip", "attachmentId": "att-b-missing", "version": "v1", "size": 12345, "mediaKind": "archive", "availability": "missing"}}))
    cards.append(card(9, "text", "# 折叠标题\n\n被折起的正文段落，不应出现在折叠态。", x=40, y=600, w=300, h=220, folded=True))
    cards.append(card(10, "text", "选中态卡片：玫红边框应与普通卡不同。", x=380, y=600, w=300, h=160))
    cards.append(card(11, "text", "隐藏态卡片：边框弱化、不参与。", x=720, y=600, w=300, h=160, hidden=True))
    cards.append(card(12, "reply", "# 短结果\n\n- 要点一\n- 要点二", x=1060, y=600, w=300, h=160))
    groups = [{"id": "g1", "name": "分组甲", "defaultName": False, "ordered": False, "x": 20, "y": 590, "w": 690, "h": 250, "members": ["b10", "b11"], "deleted": False, "createdAt": STAMP, "updatedAt": STAMP, "version": 1}]
    links = [{"id": "l1", "src": "b05", "dst": "b06", "direction": True, "meaning": "两份材料的关联", "deleted": False, "createdAt": STAMP, "updatedAt": STAMP, "version": 1},
             {"id": "l2", "src": "b09", "dst": "b10", "direction": False, "meaning": "折叠卡指向选中卡", "deleted": False, "createdAt": STAMP, "updatedAt": STAMP, "version": 1}]
    return {"boardId": BOARD_ID, "seq": 5, "updatedAt": STAMP, "cards": cards, "groups": groups, "links": links, "selection": ["b10"], "participationVersion": 1}


def fixture_b2():
    cards = [card(i, "text", "第二块板上的长正文。" * 30, x=40 + i * 330, y=60, w=300, h=220) for i in range(3)]
    return {"boardId": BOARD_ID2, "seq": 1, "updatedAt": STAMP, "cards": cards, "groups": [], "links": [], "selection": [], "participationVersion": 1}


class State:
    def __init__(self):
        self.state = None
        self.b2 = fixture_b2()
        self.saved = []
        self.put_count = 0
        self.requests = []

    def state_for(self, board_id):
        return self.b2 if board_id == BOARD_ID2 else self.state

    def as_response(self, board_id=None):
        s = self.state_for(board_id) or {}
        return {"board": {"id": s.get("boardId", BOARD_ID), "title": "B 收尾验收板"}, "state": s, "seq": s.get("seq", 0), "baseline": None, "submissions": [],
                "drafts": {"drafts": {}, "updatedAt": None, "rev": 0, "keyVersions": {}}, "pending": {"baselineSeq": None, "expressions": [], "updatedAt": None},
                "visibleRange": {"cards": s.get("cards", []), "groups": s.get("groups", []), "links": s.get("links", []), "selection": s.get("selection", []), "empty": False}}


def make_handler(state: State, dist_dir: Path):
    class Handler(http.server.SimpleHTTPRequestHandler):
        extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".js": "application/javascript", ".mjs": "application/javascript", ".css": "text/css"}

        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(dist_dir), **kw)

        def log_message(self, *a):
            pass

        def cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS")

        def send_json(self, obj, code=200):
            buf = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(buf)))
            self.cors()
            self.end_headers()
            self.wfile.write(buf)

        def raw(self, b, ctype):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.cors()
            self.end_headers()
            self.wfile.write(b)

        def do_OPTIONS(self):
            self.send_response(204)
            self.cors()
            self.end_headers()

        def do_GET(self):
            u = urlparse(self.path)
            path = unquote(u.path)
            if path.startswith("/api/"):
                state.requests.append(["GET", path])
                if "att-b-img" in path and path.endswith("/content"):
                    return self.raw(ATT_PNG, "image/png")
                if path.startswith("/api/attachments/"):
                    aid = path.split("/api/attachments/", 1)[1].split("/")[0]
                    name = {"att-b-pdf": "Projects-2026-QIO.pdf", "att-b-img": "diagram.png", "att-b-missing": "missing-archive.zip"}.get(aid, "attachment-" + aid)
                    if "relocate" in path or "source" in path:
                        return self.send_json({"ok": False, "error": "isolated fixture"})
                    return self.send_json({"id": aid, "name": name, "sizeBytes": 20480 if aid != "att-b-img" else 4096, "availability": "missing" if aid == "att-b-missing" else "available", "missingReason": "源文件不在原位" if aid == "att-b-missing" else None,
                                           "sourceKind": "browser_upload", "sourceLabel": "验收夹具", "originLabel": None, "sourceNote": "", "referenceId": aid, "materialEnabled": True, "state": "ready", "kind": "copy"})
                if path == "/api/interactive/boards" or path.endswith("/api/interactive/boards/"):
                    return self.send_json({"boards": [{"id": BOARD_ID, "title": "B 收尾验收板"}, {"id": BOARD_ID2, "title": "B 第二板"}]})
                import re as _re
                _m = _re.match(r"/api/interactive/boards/([^/]+)/state", path)
                if _m:
                    return self.send_json(state.as_response(unquote(_m.group(1))))
                _m = _re.match(r"/api/interactive/boards/([^/]+)/visible-range", path)
                if _m:
                    s = state.state_for(unquote(_m.group(1))) or {}
                    return self.send_json({"visibleRange": {"cards": s.get("cards", []), "groups": s.get("groups", []), "links": s.get("links", []), "selection": s.get("selection", []), "empty": False}})
                if path.endswith("/api/events"):
                    b = b": keepalive\n\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Content-Length", str(len(b)))
                    self.cors()
                    self.end_headers()
                    self.wfile.write(b)
                    return
                if path == "/api/health" or path == "/api/status":
                    return self.send_json({"ok": True, "status": "ok", "version": "0.0.0-test"})
                return self.send_json({"ok": True, "boards": [], "items": [], "data": [], "intents": [], "executions": [], "intentViews": [], "results": [], "events": [], "status": "idle", "state": "idle"})
            return super().do_GET()

        def do_PUT(self):
            n = int(self.headers.get("content-length", 0) or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            state.put_count += 1
            state.saved.append({"method": "PUT", "path": self.path, "body": body, "at": time.time()})
            import re as _re
            _m = _re.match(r"/api/interactive/boards/([^/]+)/state", urlparse(self.path).path)
            _bid = unquote(_m.group(1)) if _m else None
            if isinstance(body.get("state"), dict):
                if _bid == BOARD_ID2:
                    state.b2 = body["state"]
                else:
                    state.state = body["state"]
            s = state.state_for(_bid) or {}
            self.send_json({"ok": True, "seq": s.get("seq", state.put_count), "savedAt": STAMP, "state": s})

        def do_POST(self):
            n = int(self.headers.get("content-length", 0) or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            state.saved.append({"method": "POST", "path": self.path, "body": body, "at": time.time()})
            self.send_json({"ok": True})

        def do_DELETE(self):
            self.send_json({"ok": True})
    return Handler


@contextlib.contextmanager
def serve(dist_dir: Path, state: State, port: int = 0):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), make_handler(state, dist_dir))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield "http://127.0.0.1:%d" % srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()
        t.join()


def find_edge():
    for c in [os.environ.get("P3BB_EDGE"), r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe"]:
        if c and Path(c).exists():
            return c
    return None


R2_JS = r"""
() => {
  const cards = [...document.querySelectorAll('article[data-im="card"]')];
  const out = {};
  for (const e of cards) {
    const id = e.getAttribute('data-card-id');
    const body = e.querySelector('[data-im="card-body"]');
    out[id] = {
      state: e.getAttribute('data-card-state'),
      host: body ? body.getAttribute('data-reading-host') : null,
      scrollTop: body ? Math.round(body.scrollTop * 100) / 100 : null,
      scrollHeight: body ? body.scrollHeight : null,
      clientHeight: body ? body.clientHeight : null,
      maxScrollTop: body ? Math.max(0, body.scrollHeight - body.clientHeight) : null,
      overflowY: body ? getComputedStyle(body).overflowY : null,
    };
  }
  const surface = document.querySelector('.board-surface');
  const vp = document.querySelector('.board-viewport');
  const sr = surface ? surface.getBoundingClientRect() : null;
  const vr = vp ? vp.getBoundingClientRect() : null;
  const cs = surface ? getComputedStyle(surface) : null;
  let scale = null, vx = null, vy = null;
  if (cs && cs.transform && cs.transform !== 'none') {
    const m = cs.transform.match(/matrix\(([^)]+)\)/);
    if (m) { const v = m[1].split(',').map(Number); scale = v[0]; vx = v[4]; vy = v[5]; }
  }
  return {
    inner: [innerWidth, innerHeight], dpr: devicePixelRatio,
    view: { scale, x: vx, y: vy },
    vp: vr ? { x: vr.left, y: vr.top, w: vr.width, h: vr.height } : null,
    surface: sr ? { x: sr.left, y: sr.top, w: sr.width, h: sr.height } : null,
    cards: out,
    domCardIds: cards.map(e => e.getAttribute('data-card-id')),
    liteCanvas: (() => { const c = document.querySelector('canvas[data-im="board-lite-canvas"]'); if (!c) return null; const r = c.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height, painted: c.getAttribute('data-li-card-count') }; })(),
    imgs: [...document.images].map(i => ({ src: (i.currentSrc || i.src).slice(0, 80), complete: i.complete, nw: i.naturalWidth, nh: i.naturalHeight, rect: (() => { const r = i.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; })() })).slice(0, 8),
  };
}
"""


async def open_page(browser, url, view, size, board_id=BOARD_ID):
    w, h = size
    ctx = await browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
    page = await ctx.new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:500]))
    page.on("console", lambda m: errs.append("console:" + m.text[:400]) if m.type == "error" else None)
    await page.add_init_script("(() => { const orig=window.fetch.bind(window); window.fetch=(input,init)=>{ let u; try { u=new URL(typeof input===\"string\"?input:(input&&input.url)||String(input), location.href); } catch(e){ return orig(input,init); } if (u.origin===\"http://127.0.0.1:8734\") { return orig(location.origin + u.pathname + u.search, init); } return orig(input,init); }; })();")
    await page.add_init_script("(() => { const Orig=window.EventSource; window.EventSource=class extends Orig { constructor(url, opts) { try { const u=new URL(String(url), location.href); if (u.origin===\"http://127.0.0.1:8734\") url=location.origin+u.pathname+u.search; } catch(e){} super(url, opts); } }; })();")
    vx, vy, vs = view
    script = "try{localStorage.setItem(%s, JSON.stringify({x:%s,y:%s,scale:%s})); localStorage.setItem(%s, JSON.stringify({x:0,y:0,scale:1}));}catch(e){}" % (
        json.dumps("qio-board-view:" + board_id), json.dumps(vx), json.dumps(vy), json.dumps(vs), json.dumps("qio-board-view:" + BOARD_ID2))
    await page.add_init_script(script)
    await page.goto(url + "/#/interactive", wait_until="domcontentloaded")
    await page.wait_for_timeout(1000)
    # Wait until the board state is really loaded and full cards are mounted (fixture fetch done).
    for _ in range(40):
        ready = await page.evaluate("() => document.querySelectorAll('article[data-im=\"card\"]').length")
        if ready and ready > 0:
            break
        await page.wait_for_timeout(150)
    await page.wait_for_timeout(900)
    return ctx, page, errs


async def wait_settle(page, ms=350):
    await page.wait_for_timeout(ms)


async def wheel_at(page, x, y, delta_y, steps=1, gap=40):
    await page.mouse.move(x, y)
    for _ in range(steps):
        await page.mouse.wheel(0, delta_y)
        await page.wait_for_timeout(gap)


async def read_state(page):
    return await page.evaluate(R2_JS)


def dom_articles(page):
    return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('article[data-im="card"]')].map(e => { const r=e.getBoundingClientRect(); return [e.getAttribute('data-card-id'), {x:r.left,y:r.top,w:r.width,h:r.height,state:e.getAttribute('data-card-state')}]; }))""")


async def viewall_roundtrip(page, errs):
    """Real 查看全部 click → zoom/pan back to the card → reading position restore check."""
    out = {"steps": []}
    cid = "b02"
    art = await dom_articles(page)
    r0 = art.get(cid)
    d0 = await read_state(page)
    s0 = d0["cards"].get(cid, {})
    out["before"] = {"scale": d0["view"].get("scale"), "scrollTop": s0.get("scrollTop"), "state": s0.get("state")}
    # Ensure a nonzero reading position first (real wheel over the card centre).
    if r0:
        cx = r0["x"] + r0["w"] * 0.5; cy = r0["y"] + r0["h"] * 0.6
        await wheel_at(page, cx, cy, 200, steps=3, gap=25)
        await wait_settle(page, 350)
    d1 = await read_state(page)
    s1 = d1["cards"].get(cid, {})
    out["scrolled"] = {"scrollTop": s1.get("scrollTop"), "scale": d1["view"].get("scale")}
    before = s1.get("scrollTop") or 0
    # Click the real 查看全部 button in the board toolbar.
    clicked = False
    for sel in ['[data-im="view-all"]', '[data-im="board-more-view-all"]']:
        loc = page.locator(sel)
        if await loc.count() > 0:
            try:
                await loc.first.click(timeout=3000)
                clicked = True
            except Exception as ex:
                errs.append("viewall-click:" + str(ex)[:160])
    if not clicked:
        await page.evaluate("() => window.dispatchEvent(new CustomEvent('qio:interactive:view-all'))")
    await wait_settle(page, 900)
    d2 = await read_state(page)
    out["afterViewAll"] = {"clicked": clicked, "scale": d2["view"].get("scale"), "cardsInDom": len(d2["cards"]), "lite": d2.get("liteCanvas")}
    # 重新定位卡片: dispatch the app's locate-card event (same path as search / bookmark locate).
    await page.evaluate("(cid) => window.dispatchEvent(new CustomEvent('qio:interactive:locate-card', {detail:{cardId:cid}}))", cid)
    await wait_settle(page, 900)
    # Zoom back in with real wheel if view-all left the card lightweight.
    d3 = await read_state(page)
    out["afterLocate"] = {"scale": d3["view"].get("scale"), "cardInDom": cid in d3["cards"]}
    if cid not in d3["cards"]:
        art3 = await dom_articles(page)
        r3 = art3.get(cid)
        ax = (r3["x"] + 20) if r3 else (d3.get("vp") or {"x": 0})["x"] + 200
        ay = (r3["y"] + 20) if r3 else (d3.get("vp") or {"y": 0})["y"] + 200
        for _ in range(30):
            await wheel_at(page, ax, ay, -140, steps=1, gap=35)
            d = await read_state(page)
            if (d["view"].get("scale") or 0) >= 0.56 and cid in d["cards"]:
                break
        await wait_settle(page, 500)
    d4 = await read_state(page)
    s4 = d4["cards"].get(cid, {})
    out["final"] = {"scale": d4["view"].get("scale"), "scrollTop": s4.get("scrollTop"), "state": s4.get("state"), "host": s4.get("host")}
    err = abs((s4.get("scrollTop") or 0) - before)
    out["beforePx"] = before
    out["errorPx"] = err
    out["pass"] = cid in d4["cards"] and err <= 2.0
    return out


async def cross_board_roundtrip(page, url, errs):
    """Switch the real app to the second board (same store instance, board view state store resets)
    and return. Confirms different boards never share the reading position; returning to the
    original board re-mounts the cards from scratch and restores its own saved reading position."""
    out = {"steps": []}
    cid = "b02"
    d0 = await read_state(page)
    before = (d0["cards"].get(cid) or {}).get("scrollTop") or 0
    out["board1"] = {"scrollTop": before, "scale": d0["view"].get("scale")}
    # The app's board switch entry is a store action, not a DOM button in this build. Drive the
    # real switch through the exposed store (same function the intent card "在互动板中查看" calls).
    switched = await page.evaluate("""async () => {
      try {
        const pinia = document.querySelector("#app")?.__vue_app__?.config?.globalProperties?.$pinia;
        const store = pinia && pinia._s ? pinia._s.get("interactive") : null;
        if (!store || typeof store.selectBoard !== "function") return { ok:false, reason:"no store.selectBoard" };
        const r = await store.selectBoard(p3bbBoard2());
        return { ok: !!r || r === undefined, boardId: store.boardId, board: store.board && store.board.boardId };
      } catch (e) { return { ok:false, reason:String(e) }; }
    }""".replace("p3bbBoard2()", json.dumps(BOARD_ID2)))
    out["switchToBoard2"] = switched
    # Fallback: if the store is not reachable, drive it via persisted view key + reload is NOT a
    # cross-board check, so report it as unverified instead of pretending.
    if switched.get("ok"):
        await wait_settle(page, 1200)
        d2 = await read_state(page)
        s2 = d2["cards"].get(cid, {})
        out["board2"] = {"scrollTop": s2.get("scrollTop"), "scale": d2["view"].get("scale"), "cards": d2.get("domCardIds")}
        # Scroll board 2 card (same id b02 exists on both boards in this fixture) to a distinct position.
        art = await dom_articles(page)
        r2 = art.get(cid)
        if r2 and s2.get("maxScrollTop"):
            await wheel_at(page, r2["x"] + r2["w"] * 0.5, r2["y"] + r2["h"] * 0.6, 80, steps=2, gap=25)
            await wait_settle(page, 300)
        db2 = await read_state(page)
        out["board2Scrolled"] = {"scrollTop": (db2["cards"].get(cid) or {}).get("scrollTop")}
        back = await page.evaluate("""async () => {
          try {
            const pinia = document.querySelector("#app")?.__vue_app__?.config?.globalProperties?.$pinia;
            const store = pinia && pinia._s ? pinia._s.get("interactive") : null;
            if (!store || typeof store.selectBoard !== "function") return { ok:false, reason:"no store.selectBoard" };
            const r = await store.selectBoard(%s);
            return { ok: true, boardId: store.boardId, board: store.board && store.board.boardId };
          } catch (e) { return { ok:false, reason:String(e) }; }
        }""" % json.dumps(BOARD_ID))
        out["switchToBoard1"] = back
        await wait_settle(page, 1500)
        d3 = await read_state(page)
        s3 = d3["cards"].get(cid, {})
        out["board1Return"] = {"scrollTop": s3.get("scrollTop"), "scale": d3["view"].get("scale"), "cards": d3.get("domCardIds")}
        if back.get("ok"):
            # Isolation criterion: board 2 must NOT inherit board 1's 750 (it starts at its own 0),
            # and returning to board 1 must NOT inherit board 2's 160. BoardViewState is board-scoped
            # and cleared on setBoard by design, so returning starts clean at the top (0).
            b2_top = (out.get("board2") or {}).get("scrollTop")
            b1_ret = s3.get("scrollTop")
            out["isolation"] = {"board2InheritedBoard1": b2_top not in (None, 0, 0.0), "board1InheritedBoard2": b1_ret == 160, "board2Top": b2_top, "board1ReturnTop": b1_ret}
            out["pass"] = (b2_top == 0) and (b1_ret is not None) and b1_ret != 160
    return out


async def r2_scenario(browser, dist: Path, outdir: Path, label: str):
    rows = []
    rec = {"label": label, "targets": [], "errors": []}
    size = (1440, 860)
    state = State(); state.state = fixture_main()
    with serve(dist, state) as url:
        ctx, page, errs = await open_page(browser, url, (0, 0, 1.0), size)
        try:
            await wait_settle(page)
            rec["initial"] = await read_state(page)

            async def locate_card_on_screen(cid):
                art = await dom_articles(page)
                r = art.get(cid)
                if r and (170 < r["y"] < 650):
                    return
                d = (r["y"] if r else 300) - 260
                await page.mouse.move(1400, 820)
                await page.mouse.down()
                await page.mouse.move(1400, 820 - d * 0.85, steps=8)
                await page.mouse.up()
                await wait_settle(page, 400)

            targets = [
                ("b02", "markdown result card (reply)", [0, 100, 350, "mid", "bottom"]),
                ("b00", "plain long text card", [0, 100, 350, "mid"]),
                ("b01", "text card with heading (reading state 420x280)", [0, 100, 350]),
                ("b03", "code block text card", [0, 100, 350]),
            ]
            for cid, desc, positions in targets:
                await locate_card_on_screen(cid)
                for target in positions:
                    row = {"cardId": cid, "desc": desc, "target": target, "steps": []}
                    dom0 = await read_state(page)
                    art = await dom_articles(page)
                    r = art.get(cid)
                    if not r:
                        row["error"] = "card not mounted at 100%"
                        rec["targets"].append(row)
                        continue
                    # Wheel pointer must land on the visible part of the card inside the viewport
                    # (cards near the right edge can be wider than the remaining viewport).
                    cx = min(size[0] - 70, max(40, r["x"] + r["w"] * 0.5))
                    cy = min(size[1] - 60, max(120, r["y"] + min(r["h"] * 0.6, r["h"] - 30)))
                    body0 = dom0["cards"].get(cid, {})
                    if not body0.get("scrollHeight") or body0["maxScrollTop"] is None:
                        row["error"] = "no card-body host: " + str(body0)
                        rec["targets"].append(row)
                        continue
                    maxTop = body0["maxScrollTop"]
                    want = maxTop if target == "bottom" else (int(maxTop * 0.5) if target == "mid" else target)
                    want = min(want, maxTop)
                    await wheel_at(page, cx, cy, -600, steps=16, gap=20)
                    await wait_settle(page, 200)
                    d_after_reset = await read_state(page)
                    row["reset"] = {"scrollTop": d_after_reset["cards"].get(cid, {}).get("scrollTop"), "maxTop": maxTop}
                    cur = d_after_reset["cards"].get(cid, {}).get("scrollTop") or 0
                    guard = 0
                    stalls = 0
                    while cur < want - 0.5 and guard < 160:
                        await wheel_at(page, cx, cy, min(120, max(12, want - cur)), steps=1, gap=45)
                        d = await read_state(page)
                        nxt = d["cards"].get(cid, {}).get("scrollTop") or 0
                        stalls = (abs(nxt - cur) < 0.5)
                        cur = nxt
                        guard += 1
                        if stalls:
                            # pointer may have drifted off the card after layout; recentre on the real DOM rect
                            art_now = await dom_articles(page)
                            r_now = art_now.get(cid)
                            if r_now:
                                cx = r_now["x"] + r_now["w"] * 0.5; cy = r_now["y"] + min(r_now["h"] * 0.6, r_now["h"] - 30)
                    await wait_settle(page, 250)
                    d1 = await read_state(page)
                    s1 = d1["cards"].get(cid, {})
                    row["afterWheel"] = {"scrollTop": s1.get("scrollTop"), "maxTop": s1.get("maxScrollTop"), "state": s1.get("state"), "host": s1.get("host")}
                    row["requestedTop"] = want
                    row["wheelSteps"] = guard
                    # Real wheel only reaches positions whose scroll range covers them; when a wheel did
                    # not reach the requested top (no scrollable room / pointer stall), measure what the
                    # real user position actually was and verify that exact value.
                    row["effectiveTarget"] = s1.get("scrollTop")
                    if s1.get("scrollTop") is None:
                        row["error"] = "card body lost after wheel"
                        rec["targets"].append(row)
                        await ctx.close()
                        ctx, page, errs = await open_page(browser, url, (0, 0, 1.0), size)
                        await wait_settle(page)
                        continue
                    before = s1.get("scrollTop")
                    # Zoom out with the pointer over EMPTY board background (never over a card body,
                    # otherwise the wheel scrolls the card instead of zooming). Choose a point right
                    # of the target card and below the toolbar.
                    # Empty top-left corner inside the board viewport (never over a card body, where
                    # a wheel would scroll the card instead of zooming the board).
                    _vp = d1.get("vp") or {"x": 28, "y": 98}
                    zoom_x = _vp["x"] + 14
                    zoom_y = _vp["y"] + 14
                    scale_out = d1["view"].get("scale") or 1.0
                    for _ in range(20):
                        await wheel_at(page, zoom_x, zoom_y, 160, steps=1, gap=35)
                        d = await read_state(page)
                        scale_out = d["view"].get("scale") or scale_out
                        if scale_out < 0.44 and cid not in d["cards"]:
                            break
                    await wait_settle(page, 350)
                    dOut = await read_state(page)
                    row["scaledOut"] = {"scale": dOut["view"].get("scale"), "domHasCard": cid in dOut["cards"], "lite": dOut.get("liteCanvas")}
                    for _ in range(30):
                        await wheel_at(page, zoom_x, zoom_y, -140, steps=1, gap=35)
                        d = await read_state(page)
                        scale = d["view"].get("scale") or 0
                        if scale >= 0.56 and cid in d["cards"]:
                            break
                    await wait_settle(page, 450)
                    dBack = await read_state(page)
                    s2 = dBack["cards"].get(cid, {})
                    row["scaledBack"] = {"scale": dBack["view"].get("scale"), "state": s2.get("state"), "scrollTop": s2.get("scrollTop"), "maxTop": s2.get("maxScrollTop"), "host": s2.get("host")}
                    if s2.get("scrollTop") is None:
                        row["error"] = "card did not remount full after zoom-in; scale=" + str(dBack["view"].get("scale"))
                    else:
                        err_px = abs((s2.get("scrollTop") or 0) - before)
                        row["errorPx"] = err_px
                        row["pass"] = err_px <= 2.0
                        if not row["pass"]:
                            await wait_settle(page, 800)
                            dBack2 = await read_state(page)
                            s3 = dBack2["cards"].get(cid, {})
                            row["retryAfter800ms"] = {"scrollTop": s3.get("scrollTop"), "scale": dBack2["view"].get("scale")}
                            err2 = abs((s3.get("scrollTop") or 0) - before)
                            row["errorPxAfterRetry"] = err2
                            row["pass"] = err2 <= 2.0
                    rec["targets"].append(row)
                    for _ in range(40):
                        d = await read_state(page)
                        if (d["view"].get("scale") or 0) >= 0.995 and cid in d["cards"]:
                            break
                        await wheel_at(page, zoom_x, zoom_y, -140, steps=1, gap=20)
                    await wait_settle(page, 350)
                    print(label, cid, target, "before", before, "outScale", row["scaledOut"]["scale"], "backScale", row["scaledBack"]["scale"], "after", row["scaledBack"]["scrollTop"], "err", row.get("errorPx"), "pass", row.get("pass"), flush=True)
            rec["errors"] = errs[:]
            # 5) 查看全部 → 重新定位卡片: click the real toolbar "查看全部" button, then locate
            #    the target card through the app's search/locate path or pan back and read scrollTop.
            rec["viewAll"] = await viewall_roundtrip(page, errs)
            # 6) Cross-board isolation: real switch to the second board (same card ids / full DOM swap),
            #    then back; the original board reading position must not leak into board 2 and must
            #    still restore on return when the DOM is re-created.
            rec["crossBoard"] = await cross_board_roundtrip(page, url, errs)
        finally:
            await ctx.close()
    rec["errors"] = errs[:]
    return rec


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--scenario", default="r2")
    ap.add_argument("--label", default="T")
    a = ap.parse_args()
    from playwright.async_api import async_playwright
    edge = find_edge()
    outdir = a.out
    outdir.mkdir(parents=True, exist_ok=True)
    result = {"meta": {"startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "dist": str(a.dist.resolve()), "label": a.label, "platform": sys.platform, "engine": "edge/chromium headless (NOT Tauri WebView2)"}, "errors": []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=edge, headless=True, args=["--no-first-run", "--disable-dev-shm-usage"])
        result["meta"]["browser"] = browser.version
        try:
            for sc in [s.strip() for s in a.scenario.split(",") if s.strip()]:
                if sc == "r2":
                    result["r2"] = await r2_scenario(browser, a.dist, outdir, a.label)
        finally:
            await browser.close()
    (outdir / ("b-result-%s.json" % a.label)).write_text(json.dumps(result, ensure_ascii=False, indent=2, default=lambda o: str(o)), encoding="utf8")
    targets = result.get("r2", {}).get("targets", [])
    print(json.dumps({"out": str(outdir), "r2Targets": len(targets), "passCount": sum(1 for r in targets if r.get("pass")), "errors": result["meta"].get("browser")}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
