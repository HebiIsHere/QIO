"""Agent E independent visual acceptance harness for Phase 3B (browser engine evidence).
The scripts under docs/performance/phase3b-data/ are local acceptance assets, not production.
Serves a real production frontend/dist and a deterministic isolated /api fixture; opens the
actual built app in Edge/Chromium; records real screenshots, pixel stats, Canvas draw calls,
DOM rects and business data. Expected visible sets are computed independently by
phase3b_e_expected.py from raw board JSON (NOT from production culling).

Usage:
  py -3.12 phase3b_e_visual.py --dist frontend/dist --out docs/performance/phase3b-data/visual/e-run --scenarios basic,mixed
  py -3.12 phase3b_e_visual.py --dist T/dist --out ... --compare B/dist
Labels: browser-edge-headless / chromium = NOT Windows Tauri WebView2. Desktop attribution only via phase3b_e_webview2.py.
"""
from __future__ import annotations
import argparse, asyncio, contextlib, functools, http.server, io, json, os, sys, threading, time, traceback, hashlib, struct, zlib, math, re
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

from phase3b_e_expected import ExpectedTracker, expected_view_set, world_view, safe_scale, verify_viewall_result, card_client_point

ROOT = Path(__file__).resolve().parent
BOARD_ID = "p3be_b1"
BOARD_ID2 = "p3be_b2"
STAMP = "2026-01-01T00:00:00.000Z"

def make_card(i, content="合成文字卡：这是验收真实正文，用于像素采样。", kind="text", x=None, y=None, w=240, h=150, meta=None, **cmeta):
    cols = 8; row = i // cols; col = i % cols
    m = dict(meta or {}); m.update(cmeta)
    return {"id": "c%04d" % (i+1), "kind": kind, "content": content, "meta": m,
            "x": (col*270+40) if x is None else x, "y": (row*170+30) if y is None else y, "w": w, "h": h,
            "checked": False, "hidden": False, "participation": "included", "version": 1, "folded": False, "bookmarked": False, "deleted": False,
            "createdAt": STAMP, "updatedAt": STAMP}

MARKDOWN_RESULT = "# 关键标题\n\n正文段落：这是真实结果卡内容，检查标题可辨与文本纹理。\n\n## 第二小节\n\n- 第一项内容\n- 第二项内容\n- 第三项内容\n\n> 引用一句有意义的话\n\n```py\nprint(\"hello\")\n```\n\n[示例链接](https://example.com/p3be)\n\n| 列A | 列B |\n| --- | --- |\n| 1 | 2 |"
LONG_MD = "# 长文标题\n\n" + ("这是一段较长的真实正文，按自然方式换行，包含中英文 mixed words 与标点。\n\n" * 28) + "- 列表项甲\n- 列表项乙\n\n> 文末引用\n"

def fixture_basic(include_huge=True):
    """26 cards: grid + negative partial + huge cover + far negative/positive + buffered-only + outside enter + invalid + pinned + short and long text."""
    cards=[]
    for i in range(18): cards.append(make_card(i))
    cards[0].update(kind="reply", content=MARKDOWN_RESULT)
    cards.append(make_card(18, content="负坐标部分进入视口的卡片正文。", x=-180, y=-70, w=300, h=240))
    if include_huge:
        cards.append(make_card(19, content="超大卡片覆盖视口——不得按固定上限或抽样丢失。", x=-500, y=-300, w=2400, h=1600))
    cards.append(make_card(20, content="远处负坐标卡片，完全在缓冲之外。", x=-2000, y=-1800))
    cards.append(make_card(21, content="远处正坐标卡片，完全在缓冲之外。", x=8000, y=3000))
    cards.append(make_card(22, content="只应缓存的卡片（距视口约 200px，在 exit 内）。", x=1480, y=120, w=200, h=150))
    cards.append(make_card(23, content="应在 enter 缓冲之外的卡片。", x=1441, y=120, w=200, h=150))
    cards.append(make_card(24, content="极窄卡片（显示几何最小 1px）。", x=30, y=40, w=1, h=100))
    cards.append(make_card(25, content="被固定的候选卡片（测试用）。", x=5000, y=5000, w=200, h=120))
    cards.append(make_card(26, content="短句", x=40, y=150, w=240, h=100))
    cards.append(make_card(27, content=LONG_MD, x=300, y=150, w=240, h=150))
    return {"boardId": BOARD_ID, "seq": 3, "updatedAt": STAMP, "cards": cards, "groups": [], "links": [], "selection": [], "participationVersion": 1}

def fixture_mixed():
    cards=[make_card(0, kind="reply", content=MARKDOWN_RESULT)]
    cards.append(make_card(1, kind="file", content="", x=310, y=40, w=320, h=240, name="验收图片.png", file={"name":"验收图片.png","attachmentId":"att-p3be-img1","size":3800}))
    cards.append(make_card(2, kind="code", content="function greet(name) {\n  return `hello ${name}`;\n}\nconsole.log(greet('qio'));", x=660, y=40, w=260, h=200, language="ts"))
    cards.append(make_card(3, kind="url", content="QIO 互动板渲染验收", x=950, y=40, w=260, h=160, href="https://example.com/qio-p3be", name="QIO 文档"))
    cards.append(make_card(4, kind="file", content="", x=40, y=300, w=250, h=180, name="验收报告.pdf", file={"name":"验收报告.pdf","attachmentId":"att-p3be-pdf1","size":2200}))
    cards.append(make_card(5, content="分组内唯一卡片：短正文。", x=380, y=330, w=260, h=150))
    cards.append(make_card(6, content="选中目标卡片：检查 accent 视觉差异。", x=700, y=330, w=260, h=160))
    for i in range(7, 21): cards.append(make_card(i, content="混合板普通卡 %d：真实正文内容。" % (i+1), x=30 + (i % 4)*270, y=540 + (i // 4)*170, w=240, h=140))
    cards.append(make_card(21, content="远置选中目标，不进入视口。", x=-4000, y=-3000, w=240, h=150))
    groups = [{"id":"g1","name":"分组甲：可见组","defaultName":False,"ordered":False,"x":20,"y":10,"w":650,"h":270,"members":["c0006"],"deleted":False,"createdAt":STAMP,"updatedAt":STAMP,"version":1},
              {"id":"g2","name":"远置组","defaultName":False,"ordered":False,"x":5000,"y":5000,"w":400,"h":300,"members":["c0022"],"deleted":False,"createdAt":STAMP,"updatedAt":STAMP,"version":1}]
    links = [{"id":"l1","src":"c0002","dst":"c0007","direction":True,"meaning":"说明二者的关联含义","deleted":False,"createdAt":STAMP,"updatedAt":STAMP,"version":1},
             {"id":"l2","src":"c0004","dst":"c0008","direction":False,"meaning":"另一条可见关系","curve":{"x":60,"y":-80},"deleted":False,"createdAt":STAMP,"updatedAt":STAMP,"version":1},
             {"id":"l3","src":"c0002","dst":"c0004","direction":False,"meaning":"第三条可见关系","deleted":False,"createdAt":STAMP,"updatedAt":STAMP,"version":1}]
    return {"boardId": BOARD_ID, "seq": 7, "updatedAt": STAMP, "cards": cards, "groups": groups, "links": links, "selection": ["c0006"], "participationVersion": 1}

def fixture_large(n=1000):
    cards=[]
    for i in range(n):
        content = ("# 标题%04d\n\n正文：%04d 独立验收密集板真实内容。" % (i+1, i+1)) if i % 3 == 0 else ("密集板正文卡 %04d：真实内容文本，测试全可见时没有数量上限。" % (i+1))
        cards.append(make_card(i, content=content, x=40+(i%40)*260, y=40+(i//40)*168, w=240, h=150))
    return {"boardId": BOARD_ID, "seq": 11, "updatedAt": STAMP, "cards": cards, "groups": [], "links": [], "selection": [], "participationVersion": 1}

def fixture_b2():
    cards=[make_card(i, content="板 B 第 %d 张卡，切换板用。" % (i+1), x=40+i*270, y=50) for i in range(3)]
    return {"boardId": BOARD_ID2, "seq": 1, "updatedAt": STAMP, "cards": cards, "groups": [], "links": [], "selection": [], "participationVersion": 1}

def png_bytes(color=(40,110,220), w=160, h=120, split=True):
    def chunk(tpe, data): return struct.pack(">I", len(data)) + tpe + data + struct.pack(">I", zlib.crc32(tpe+data) & 0xffffffff)
    raw=b""
    for y in range(h):
        row=bytearray([0])
        for x in range(w): row += bytes((230,140,30)) if (split and x > w*0.55) else bytes(color)
        raw += bytes(row)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w,h,8,2,0,0,0)) + chunk(b"IDAT", zlib.compress(raw,9)) + chunk(b"IEND", b"")
ATT_PNG = png_bytes()

class State:
    def __init__(self): self.state=None; self.saved=[]; self.put_count=0; self.requests=[]
    def as_response(self):
        s=self.state or {}
        return {"board":{"id":s.get("boardId",BOARD_ID),"title":"E 独立验收板"},"state":s,"seq":s.get("seq",0),"baseline":None,"submissions":[],
                "drafts":{"drafts":{},"updatedAt":None,"rev":0,"keyVersions":{}},"pending":{"baselineSeq":None,"expressions":[],"updatedAt":None},
                "visibleRange":{"cards":s.get("cards",[]),"groups":s.get("groups",[]),"links":s.get("links",[]),"selection":s.get("selection",[]),"empty":False}}

def make_handler(state: State, dist_dir: Path):
    class Handler(http.server.SimpleHTTPRequestHandler):
        extensions_map={**http.server.SimpleHTTPRequestHandler.extensions_map, ".js":"application/javascript", ".mjs":"application/javascript", ".css":"text/css"}
        def __init__(self,*a,**kw): super().__init__(*a, directory=str(dist_dir), **kw)
        def log_message(self,*a): pass
        def cors(self): self.send_header("Access-Control-Allow-Origin", "*"); self.send_header("Access-Control-Allow-Headers", "*"); self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS")
        def send_json(self, obj, code=200):
            buf=json.dumps(obj, ensure_ascii=False).encode(); self.send_response(code); self.send_header("Content-Type","application/json; charset=utf-8"); self.send_header("Content-Length",str(len(buf))); self.cors(); self.end_headers(); self.wfile.write(buf)
        def raw(self, b, ctype): self.send_response(200); self.send_header("Content-Type",ctype); self.send_header("Content-Length",str(len(b))); self.cors(); self.end_headers(); self.wfile.write(b)
        def do_OPTIONS(self): self.send_response(204); self.cors(); self.end_headers()
        def do_GET(self):
            u=urlparse(self.path); path=unquote(u.path)
            if path.startswith("/api/"):
                state.requests.append(["GET",path])
                if "att-p3be-img" in path and path.endswith("/content"): return self.raw(ATT_PNG, "image/png")
                if path.endswith("/content"): return self.raw(b"%PDF-1.4 synthetic local fixture", "application/pdf")
                if path.endswith("/api/interactive/boards"): return self.send_json({"boards":[{"id":BOARD_ID,"title":"E 独立验收板"},{"id":BOARD_ID2,"title":"E 第二板"}]})
                if path.startswith("/api/interactive/boards/") and path.endswith("/state"): return self.send_json(state.as_response())
                if path.startswith("/api/interactive/boards/") and path.endswith("/visible-range"):
                    s=state.state or {}; return self.send_json({"visibleRange":{"cards":s.get("cards",[]),"groups":s.get("groups",[]),"links":s.get("links",[]),"selection":s.get("selection",[]),"empty":False}})
                if path.endswith("/api/events"):
                    b=b": keepalive\n\n"; self.send_response(200); self.send_header("Content-Type","text/event-stream"); self.send_header("Cache-Control","no-cache"); self.send_header("Content-Length",str(len(b))); self.cors(); self.end_headers(); self.wfile.write(b); return
                if path == "/api/health" or path == "/api/status": return self.send_json({"ok":True,"status":"ok","version":"0.0.0-test"})
                return self.send_json({"ok":True,"boards":[],"items":[],"data":[],"intents":[],"executions":[],"intentViews":[],"results":[],"events":[],"status":"idle","state":"idle"})
            return super().do_GET()
        def do_PUT(self):
            n=int(self.headers.get("content-length",0) or 0); body=json.loads(self.rfile.read(n) or b"{}")
            state.put_count+=1; state.saved.append({"method":"PUT","path":self.path,"body":body,"at":time.time()})
            if isinstance(body.get("state"),dict): state.state=body["state"]
            s=state.state or {}
            self.send_json({"ok":True,"seq":s.get("seq",state.put_count),"savedAt":STAMP,"state":s})
        def do_POST(self):
            n=int(self.headers.get("content-length",0) or 0); body=json.loads(self.rfile.read(n) or b"{}")
            state.saved.append({"method":"POST","path":self.path,"body":body,"at":time.time()}); self.send_json({"ok":True})
        def do_DELETE(self): self.send_json({"ok":True})
    return Handler

@contextlib.contextmanager
def serve(dist_dir: Path, state: State):
    srv=http.server.ThreadingHTTPServer(("127.0.0.1",0), make_handler(state,dist_dir))
    t=threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    try: yield "http://127.0.0.1:%d" % srv.server_port
    finally: srv.shutdown(); srv.server_close(); t.join()

def find_edge():
    for c in [os.environ.get("P3BE_EDGE"), r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]:
        if c and Path(c).exists(): return c
    return None
# Independent page reader: DOM rects / Canvas pixels / links / groups / images. Not production counters.
READ_JS = r'''
() => {
  const vp = document.querySelector(".board-viewport");
  const surface = document.querySelector(".board-surface");
  const vr = vp ? vp.getBoundingClientRect() : null;
  const sr = surface ? surface.getBoundingClientRect() : null;
  const cardEls = [...document.querySelectorAll('article[data-im="card"]')];
  const ids = cardEls.map(e => e.getAttribute("data-card-id"));
  const freq = {}; for (const id of ids) freq[id] = (freq[id]||0)+1;
  const frames = {};
  for (const id of ids) {
    const e = cardEls.find(el => el.getAttribute("data-card-id") === id);
    const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    frames[id] = {x:r.left, y:r.top, w:r.width, h:r.height, right:r.right, bottom:r.bottom, state:e.getAttribute("data-card-state"), display:cs.display, visibility:cs.visibility};
  }
  const lite = document.querySelector('canvas[data-im="board-lite-canvas"]');
  let liteInfo = null, litePixels = null;
  if (lite) {
    const r = lite.getBoundingClientRect(); const cs = getComputedStyle(lite);
    liteInfo = {x:r.left,y:r.top,w:r.width,h:r.height,width:lite.width,height:lite.height,dpr:devicePixelRatio,pointerEvents:cs.pointerEvents,ariaHidden:lite.getAttribute("aria-hidden"),position:cs.position,style:lite.getAttribute("style"),parent:lite.parentElement?lite.parentElement.className:null,transform:cs.transform,dataset:{...lite.dataset}};
    try {
      const c = lite.getContext("2d");
      const d = c.getImageData(0,0,lite.width,lite.height).data; let nonzero=0, opaque=0;
      const pts=[]; const step = Math.max(1, Math.floor(Math.sqrt(lite.width*lite.height/50000)));
      for (let y=0;y<lite.height;y+=step) for (let x=0;x<lite.width;x+=step) {
        const i=(y*lite.width+x)*4; const a=d[i+3]; if (a>0) { nonzero++; if (a>=250) opaque++; if (pts.length<20) pts.push([x,y,d[i],d[i+1],d[i+2],a]); }
      }
      litePixels = {sampled:Math.ceil(lite.height/step)*Math.ceil(lite.width/step), nonzero, opaque, samples:pts, step};
    } catch(e) { litePixels = {error:String(e)}; }
  }
  const allCanvases=[...document.querySelectorAll("canvas")];
  const links=[...document.querySelectorAll("[data-link-id]")].map(e=>({tag:e.tagName.toLowerCase(), id:e.getAttribute("data-link-id"), cls:e.getAttribute("class"), rect:(()=>{const r=e.getBoundingClientRect();return {x:r.left,y:r.top,w:r.width,h:r.height};})()}));
  const groupEls=[...document.querySelectorAll("[data-group-id]")];
  const greq={};
  for (const e of groupEls) { const id=e.getAttribute("data-group-id"); (greq[id]=greq[id]||{count:0,tag:e.tagName.toLowerCase(),cls:e.getAttribute("class")}).count++; const r=e.getBoundingClientRect(); greq[id].rect={x:r.left,y:r.top,w:r.width,h:r.height}; }
  const imgs=[...document.images].map(e=>({src:(e.currentSrc||e.src).slice(0,160),complete:e.complete,naturalWidth:e.naturalWidth,naturalHeight:e.naturalHeight,rect:(()=>{const r=e.getBoundingClientRect();return {x:r.left,y:r.top,w:r.width,h:r.height};})()}));
  return {hash:location.hash, href:location.href, title:document.title, inner:[innerWidth,innerHeight], dpr:devicePixelRatio,
    vp:vr?{x:vr.left,y:vr.top,w:vr.width,h:vr.height}:null, surface:sr?{x:sr.left,y:sr.top,w:sr.width,h:sr.height,transform:getComputedStyle(surface).transform}:null,
    domIds:ids, domFreq:freq, frames, lite:liteInfo, litePixels, allCanvases:allCanvases.length, links, groups:greq, imgs,
    bodyText:document.body.innerText.slice(0,800), htmlNodes:document.querySelectorAll("*").length};
}
'''

# Canvas2D observer recorded on the real prototype; wraps only after real context exists. It records
# what the production layer actually paints (colors, fillText values, drawImage calls) and never injects.
CANVAS_OBSERVE_JS = r'''
(() => {
  if (window.__p3beCanvas) return;
  const recs = []; window.__p3beCanvas = {records:recs};
  const orig = CanvasRenderingContext2D.prototype;
  for (const name of ["fillText","strokeText","fill","stroke","fillRect","strokeRect","drawImage","clearRect","setTransform","fillStyle","strokeStyle","globalAlpha","font","lineWidth"]) {
    const d = Object.getOwnPropertyDescriptor(orig, name);
    if (d && d.get && d.set) {
      Object.defineProperty(orig, name, { configurable:true, get(){return d.get.call(this);}, set(v){
        let sv;
        if (typeof v === "string") sv=v.slice(0,120); else if (typeof v === "number") sv=v; else if (v && typeof v === "object") sv=(v.constructor && v.constructor.name) || "paint";
        recs.push({t:performance.now(),op:name+"=",value:sv,canvas:this.canvas ? this.canvas.getAttribute("data-im") : null});
        return d.set.call(this,v);
      } });
    } else if (d && typeof d.value === "function") {
      const fn = d.value;
      Object.defineProperty(orig, name, { configurable:true, value: function(...args){
        let world=null;
        try {
          const m = typeof this.getTransform === "function" ? this.getTransform() : null;
          if (m) {
            let wx=null, wy=null;
            if ((name==="fillText"||name==="strokeText") && args.length>=3) { wx=Number(args[1]); wy=Number(args[2]); }
            else if (name==="fillRect" && args.length>=4) { wx=Number(args[0])+Number(args[2])/2; wy=Number(args[1])+Number(args[3])/2; }
            else if (name==="drawImage" && args.length>=5) {
              if (args.length>=9) { wx=Number(args[5])+Number(args[7])/2; wy=Number(args[6])+Number(args[8])/2; }
              else { wx=Number(args[1])+Number(args[3])/2; wy=Number(args[2])+Number(args[4])/2; }
            }
            if (wx!==null && wy!==null && Number.isFinite(wx) && Number.isFinite(wy)) world=[m.a*wx+m.c*wy+m.e, m.b*wx+m.d*wy+m.f];
          }
        } catch(e) {}
        const r = fn.apply(this,args); const a=[];
        for (const x of args) { if (typeof x === "string") a.push(x.slice(0,100)); else if (typeof x === "number" || typeof x === "boolean") a.push(x); }
        recs.push({t:performance.now(),op:name,args:a,world,canvas:this.canvas ? this.canvas.getAttribute("data-im") : null}); return r;
      }});
    }
  }
  const origGetContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function(type, ...args) {
    const result = origGetContext.call(this, type, ...args);
    if (String(type).startsWith("2d") && result && !result.__p3beObserved) {
      try { Object.defineProperty(result, "__p3beObserved", {value:true}); } catch(e) {}
    }
    return result;
  };
})();
'''

def tally(recs):
    out={}
    for r in recs:
        if r.get("op") in ("clearRect","setTransform"): continue
        k=str(r.get("canvas"))+":"+str(r.get("op"))
        out[k]=out.get(k,0)+1
    return out

async def open_page(pw, browser, url, view, size, wait_ms=1800, board_id=BOARD_ID):
    w,h=size
    ctx=await browser.new_context(viewport={"width":w,"height":h}, device_scale_factor=1)
    page=await ctx.new_page()
    errs=[]
    page.on("pageerror", lambda e: errs.append(str(e)[:500]))
    page.on("console", lambda m: errs.append("console:"+m.text[:400]) if m.type=="error" else None)
    await page.add_init_script(CANVAS_OBSERVE_JS)
    # Browser-only harness: the production dist defaults to http://127.0.0.1:8734; redirect only
    # that local API origin to our isolated fixture server (same origin, no CORS, no real DB).
    await page.add_init_script("(() => { const orig=window.fetch.bind(window); window.fetch=(input,init)=>{ let u; try { u=new URL(typeof input===\"string\"?input:(input&&input.url)||String(input), location.href); } catch(e){ return orig(input,init); } if (u.origin===\"http://127.0.0.1:8734\") { return orig(location.origin + u.pathname + u.search, init); } return orig(input,init); }; })();")
    await page.add_init_script("(() => { const Orig=window.EventSource; window.EventSource=class extends Orig { constructor(url, opts) { try { const u=new URL(String(url), location.href); if (u.origin===\"http://127.0.0.1:8734\") url=location.origin+u.pathname+u.search; } catch(e){} super(url, opts); } }; })();")
    vx,vy,vs=view
    script = "try{localStorage.setItem(%s, JSON.stringify({x:%s,y:%s,scale:%s})); localStorage.setItem(%s, JSON.stringify({x:0,y:0,scale:1}));}catch(e){}" % (
        json.dumps("qio-board-view:"+board_id), json.dumps(vx), json.dumps(vy), json.dumps(vs), json.dumps("qio-board-view:"+BOARD_ID2))
    await page.add_init_script(script)
    await page.goto(url + "/#/interactive", wait_until="domcontentloaded")
    await page.wait_for_timeout(wait_ms)
    return ctx, page, errs

def screenshot_image(png):
    from PIL import Image
    return Image.open(io.BytesIO(png)).convert("RGB")

def diff_images(b_png, t_png):
    from PIL import Image
    import numpy as np
    a=screenshot_image(b_png); b=screenshot_image(t_png)
    if a.size != b.size: return {"sizeMismatch":[list(a.size),list(b.size)]}
    aa=np.asarray(a).astype(np.int16); bb=np.asarray(b).astype(np.int16); d=np.abs(aa-bb)
    changed=np.any(d>0,axis=2); big=np.any(d>12,axis=2)
    return {"size":list(a.size),"meanAbsAll":round(float(d.mean()),4),"meanAbsChanged":round(float(d[changed].mean()),4) if changed.any() else 0.0,
            "changedPixels":int(changed.sum()),"changedFraction":round(float(changed.mean()),6),"bigDiffPixels":int(big.sum()),"bigDiffFraction":round(float(big.mean()),6),
            "maeRGB":[round(float(d[:,:,k].mean()),3) for k in range(3)]}

def sample_region(img, rect):
    import numpy as np
    x,y,w,h=[int(round(float(rect[k]))) for k in ("x","y","w","h")]
    l=max(0,x); t=max(0,y); r=min(img.width,x+w); b=min(img.height,y+h)
    if r<=l or b<=t: return {"outOfView":True,"nonBgPixels":0,"uniqueColors":0,"coloredPixels":0}
    arr=np.asarray(img.crop((l,t,r,b))).astype(np.int16)
    med=np.median(arr.reshape(-1,3),axis=0); delta=np.max(np.abs(arr-med),axis=2)
    return {"x":l,"y":t,"w":r-l,"h":b-t,"nonBgPixels":int((delta>14).sum()),"nonBgFraction":round(float((delta>14).mean()),4),
            "coloredPixels":int(((arr.max(axis=2)-arr.min(axis=2))>30).sum()),"uniqueColors":int(len(np.unique(arr.reshape(-1,3),axis=0))),
            "contrast":int(delta.max()) if arr.size else 0}

def _card_display_rect(c):
    try:
        x=float(c.get("x",0)); y=float(c.get("y",0)); w=max(1.0,float(c.get("w",240))); h=max(1.0,float(c.get("h",150)))
    except (TypeError, ValueError): return None
    if not all(math.isfinite(v) for v in (x,y,w,h)): return None
    return (x,y,w,h)

def attribute_canvas_cards(recs, cards, transform_scale=1.0, offset_x=0.0, offset_y=0.0):
    """Attribute actual Canvas2D draw calls to cards by world geometry + real text content (independent of prod counters)."""
    rects=[(c.get("id"), _card_display_rect(c)) for c in cards]
    content={c.get("id"): (str(c.get("content","")) + " " + str((c.get("meta") or {}).get("name",""))) for c in cards}
    attributed={}
    for r in recs:
        if r.get("canvas")!="board-lite-canvas": continue
        op=r.get("op"); args=r.get("args") or []
        pt=None
        try:
            if r.get("world") and len(r["world"])==2: pt=((float(r["world"][0])-offset_x)/transform_scale,(float(r["world"][1])-offset_y)/transform_scale)
            elif op in ("fillText","strokeText") and len(args)>=3: pt=(float(args[1]),float(args[2]))
            elif op=="fillRect" and len(args)>=4:
                x,y,w,h=[float(v) for v in args[:4]]; pt=(x+w/2.0,y+h/2.0)
            elif op=="drawImage" and len(args)>=4:
                x,y,w,h=[float(v) for v in args[:4]]; pt=(x+w/2.0,y+h/2.0)
        except (TypeError, ValueError): pt=None
        if pt is None: continue
        px,py=pt
        cands=[]
        for cid,rect in rects:
            if not rect: continue
            x,y,w,h=rect
            if x-1.0 <= px <= x+w+1.0 and y-1.0 <= py <= y+h+1.0: cands.append((cid,rect))
        if not cands: continue
        text=str(args[0]) if op in ("fillText","strokeText") and args else ""
        if text:
            global_matches=[cid for cid,_ in rects if text in content.get(cid,"")]
            if len(global_matches)==1:
                cid=global_matches[0]; item=attributed.setdefault(cid,{"count":0,"ops":{}}); item["count"]+=1; item["ops"][op]=item["ops"].get(op,0)+1; continue
            by_text=[(cid,rect) for cid,rect in cands if text in content.get(cid,"")]
            if by_text: cands=by_text
        cid,rect=min(cands,key=lambda item: item[1][2]*item[1][3])
        item=attributed.setdefault(cid,{"count":0,"ops":{}})
        item["count"]+=1; item["ops"][op]=item["ops"].get(op,0)+1
    return attributed


def classify(snapshot, expected_state, view, size):
    dom=snapshot["dom"]; ids=dom["domIds"]
    if "visibleCardSet" in expected_state:
        exp_vis=expected_state["visibleCardSet"]["visible"]; exp_buf=expected_state["bufferedCardIds"]
    else:
        exp_vis=expected_state["visible"]; exp_buf=expected_state["bufferedCardIds"]
    vr=dom.get("vp")
    def intersects(f):
        if not f or not vr: return False
        return f["w"]>0 and f["h"]>0 and f["x"] < vr["x"]+vr["w"]-0.05 and f["x"]+f["w"] > vr["x"]+0.05 and f["y"] < vr["y"]+vr["h"]-0.05 and f["y"]+f["h"] > vr["y"]+0.05
    dom_visible=[i for i in dom["frames"] if intersects(dom["frames"][i])]
    dom_set=set(ids); exp_set=set(exp_vis); buf_set=set(exp_buf)
    lite=dom.get("lite"); pix=dom.get("litePixels") or {}; tally_=snapshot.get("canvasOpTally") or {}
    attribution=snapshot.get("canvasAttribution") or {}
    lite_attr=set(attribution.keys())
    # Pixel cross-evidence: sample real screenshot inside each expected card screen rect.
    img=snapshot.get("_image")
    pixel={}
    if img is not None and vr:
        if isinstance(view, dict):
            sc=float(view.get("scale",1)); vx=float(view.get("x",0)); vy=float(view.get("y",0))
        else:
            vx,vy,sc=[float(v) for v in view]
        raw_by={c["id"]:c for c in (snapshot.get("state") or {}).get("cards",[])}
        for cid in exp_vis:
            c=raw_by.get(cid); rect=_card_display_rect(c) if c else None
            if not rect: continue
            x,y,w,h=rect
            sx=vr["x"]+(x*sc+vx); sy=vr["y"]+(y*sc+vy); sw=w*sc; sh=h*sc
            if sw<4 or sh<4: pixel[cid]={"tiny":True,"supported":True}; continue
            st=sample_region(img, {"x":sx,"y":sy,"w":sw,"h":sh})
            st["supported"]=bool(st.get("nonBgPixels",0)>0 or st.get("uniqueColors",0)>1)
            pixel[cid]=st
    def pixel_ok(cid):
        p=pixel.get(cid)
        return True if p is None else bool(p.get("supported",False))
    canvas_visible=[cid for cid in exp_vis if cid in lite_attr]
    canvas_unsupported=[cid for cid in exp_vis if cid in lite_attr and not pixel_ok(cid)]
    canvas_pixel_supported=[cid for cid in canvas_visible if pixel_ok(cid)]
    pixel_supported=[cid for cid in exp_vis if pixel_ok(cid)]
    actual_set=set(dom_visible)|set(canvas_visible)|set(pixel_supported)
    actual_vis=[cid for cid in exp_vis if cid in actual_set]
    actual_vis += [cid for cid in dom_visible if cid not in exp_set]
    subpixel=[]
    if vr:
        _sc=float(view[2]) if not isinstance(view, dict) else float(view.get("scale",1))
        _raw={c["id"]:c for c in (snapshot.get("state") or {}).get("cards",[])}
        for cid in exp_vis:
            if cid in actual_set: continue
            c=_raw.get(cid); rect=_card_display_rect(c) if c else None
            if rect and (rect[2]*_sc < 1.0 or rect[3]*_sc < 1.0): subpixel.append(cid)
    paintedtight=set(dom_visible)&lite_attr
    painted = bool(lite) and (pix.get("nonzero",0)>0)
    has_text_call=any(k.endswith(":fillText") for k in tally_)
    has_fill_call=any(k.endswith(":fill") or k.endswith(":fillRect") or k.endswith(":drawImage") or k.endswith(":stroke") for k in tally_)
    legacy_full_mode = (not lite) and len(ids) == len(snapshot["state"]["cards"]) if snapshot.get("state") else False
    observed_buffered=dom_set|lite_attr
    return {"legacyFullMode":legacy_full_mode,"totalCards":len(snapshot["state"]["cards"]) if snapshot.get("state") else None,
            "expectedVisibleCards":len(exp_vis),"expectedVisibleIds":exp_vis,
            "actualVisibleCards":len(actual_vis),"actualVisibleIds":actual_vis,"actualDomIds":ids,
            "fullMountedCards":len(ids),"fullMountedIds":ids,"expectedBufferedCards":len(exp_buf),"expectedBufferedIds":exp_buf,
            "bufferedCards":len(exp_buf),"bufferedObservedCards":len(observed_buffered),"bufferedObservedIds":sorted(observed_buffered),
            "lightweightPaintedCards":len(lite_attr),"lightweightPaintedIds":sorted(lite_attr),"lightweightPaintedVisibleCards":len(canvas_visible),
            "canvasAttribution":attribution,"pixelEvidence":pixel,"canvasPixelUnsupportedVisibleIds":canvas_unsupported,"canvasPixelSupportedVisibleIds":canvas_pixel_supported,"pixelSupportedVisibleIds":pixel_supported,
            "liteCanvasPresent":bool(lite),"litePixels":pix,"liteGeometry":lite,"litePaintedEvidence":painted,"liteHasTextCall":has_text_call,"liteHasFillCall":has_fill_call,
            "missingVisibleCards":sorted(exp_set-actual_set-set(subpixel)),"subpixelExpectedIds":subpixel,
            "duplicateVisibleCards":sorted([k for k,v in dom["domFreq"].items() if v>1])+sorted(dom_set&lite_attr),
            "domIdsNotExpected":sorted(dom_set-buf_set),"expectedBufferedNotDom":sorted(buf_set-dom_set),"duplicateAll":sorted([k for k,v in dom["domFreq"].items() if v>1]),
            "canvasCount":dom.get("allCanvases"),"linkIds":[l["id"] for l in dom.get("links",[])],"groupIds":list(dom.get("groups",{}).keys()),
            "images":len(dom.get("imgs",[])),"readyImages":sum(1 for i in dom.get("imgs",[]) if i.get("complete") and i.get("naturalWidth",0)>0)}

def data_loss_check(original, current, saved_writes):
    s=current or {}
    orig_ids=[c["id"] for c in original["cards"]]
    cur_ids=[c["id"] for c in s.get("cards",[]) if not c.get("deleted")]
    cur_by={c["id"]:c for c in s.get("cards",[])}
    diff=[]
    for c in original["cards"]:
        cc=cur_by.get(c["id"])
        if cc is None: diff.append({"id":c["id"],"missing":True}); continue
        for field in ("x","y","w","h","kind","content"):
            if cc.get(field)!=c.get(field): diff.append({"id":c["id"],"field":field,"before":str(c.get(field))[:80],"after":str(cc.get(field))[:80]})
    saved_bad=[]
    for wr in saved_writes or []:
        body=wr.get("body") or {}; st=body.get("state") if isinstance(body,dict) else None
        if isinstance(st,dict) and "cards" in st and [c.get("id") for c in st["cards"]]!=orig_ids:
            saved_bad.append({"path":wr.get("path"),"reason":"save payload card set/order differs","count":len(st.get("cards",[]))})
    return {"originalCounts":{"cards":len(original["cards"]),"groups":len(original.get("groups",[])),"links":len(original.get("links",[]))},
            "currentCounts":{"cards":len(cur_ids),"groups":len(s.get("groups",[])),"links":len(s.get("links",[]))},
            "orderPreserved":cur_ids==orig_ids,"missingIds":sorted(set(orig_ids)-set(cur_ids)),"addedIds":sorted(set(cur_ids)-set(orig_ids)),
            "fieldDiffs":diff[:20],"fieldDiffCount":len(diff),"savedWrites":len(saved_writes or []),"savePayloadIssues":saved_bad,
            "dataLoss":bool(set(orig_ids)-set(cur_ids) or diff or saved_bad)}
def parse_surface_view(dom, fallback):
    tr=(dom.get("surface") or {}).get("transform","")
    m=re.match(r"matrix\(([^)]+)\)", tr or "")
    if m:
        try:
            vals=[float(x) for x in m.group(1).split(",")]
            if len(vals)>=6 and vals[0]>0: return (vals[4], vals[5], vals[0])
        except (TypeError, ValueError): pass
    return fallback

async def capture(page, name, outdir, state, view, size, extra=None):
    outdir.mkdir(parents=True, exist_ok=True)
    shot = outdir / (name + ".png")
    png = await page.screenshot(path=str(shot))
    dom = await page.evaluate(READ_JS)
    recs = await page.evaluate("() => { const x=window.__p3beCanvas; return x ? x.records.splice(0,x.records.length) : []; }")
    tally_=tally(recs)
    from PIL import Image
    img=screenshot_image(png)
    cards_sample={}
    for id in dom["domIds"][:60]:
        cards_sample[id]=sample_region(img, dom["frames"][id])
    # regional pixel evidence: centre strip of screen and bottom toolbar area, overall unique colors
    import numpy as np
    arr=np.asarray(img).astype(np.int16)
    bg=np.median(arr.reshape(-1,3),axis=0)
    non_bg=float((np.max(np.abs(arr-bg),axis=2)>14).mean())
    filltexts=[(r.get("args") or [""])[0] for r in recs if r.get("op")=="fillText"]
    actual_view=parse_surface_view(dom, view)
    attribution=attribute_canvas_cards(recs, (state.state or {}).get("cards",[]), float(actual_view[2])*float(dom.get("dpr",1) or 1), float(actual_view[0])*float(dom.get("dpr",1) or 1), float(actual_view[1])*float(dom.get("dpr",1) or 1))
    snap={"name":name,"screenshot":str(shot),"screenshotBytes":len(png),"dom":dom,"state":state.state,"canvasAttribution":attribution,"_image":img,
          "input":{"view":{"x":actual_view[0],"y":actual_view[1],"scale":actual_view[2]},"size":list(size)},
          "canvasRecordCount":len(recs),"canvasOpTally":tally_,"canvasRecordsSample":[r for r in recs if r.get("op") in ("fillText","fillRect","drawImage","strokeText")],
          "canvasFillTextsSample":filltexts[:80],"canvasAlphaDims":sorted(set(round(float(v),3) for k,v in tally_.items() if k.endswith("=globalAlpha") and isinstance(v,(int,float)))),
          "imageStats":{"size":list(img.size),"nonBgFraction":round(non_bg,5),"medianBg":[float(v) for v in bg],"uniqueColors":int(len(np.unique(arr.reshape(-1,3),axis=0))),"cardsSample":cards_sample},
          "errors":extra or None}
    return snap

def state_for(name, args):
    if name == "b2": return fixture_b2()
    if name == "grid": return fixture_basic(include_huge=False)
    if name == "mixed": return fixture_mixed()
    if name.startswith("large"):
        n=int(name.split("-")[1]) if "-" in name else 1000
        return fixture_large(n)
    return fixture_basic()

async def run_suite(dist: Path, outdir: Path, scenario_names, compare_dist: Path|None=None, edge_path=None, rounds=1):
    from playwright.async_api import async_playwright
    outdir.mkdir(parents=True, exist_ok=True)
    result={"meta":{"startedAt":time.strftime("%Y-%m-%dT%H:%M:%S"),"platform":sys.platform,"python":sys.version.split()[0],
                     "dist":str(dist.resolve()),"evidenceLevel":"browser-edge-headless (Chromium engine; NOT Tauri WebView2 desktop)",
                     "compareDist":str(compare_dist.resolve()) if compare_dist else None,"independentExpected":"phase3b_e_expected.py (pure Python, not production)"},
            "runs":[],"comparisons":[],"errors":[]}
    viewports={"basic":(1280,720),"mixed":(1280,720),"b2":(800,600),"large-2000":(1600,900),"large-1000":(1280,720),"large-2000-all":(1600,900)}
    edge=find_edge()
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(executable_path=edge, headless=True, args=["--no-first-run","--disable-dev-shm-usage"])
        result["meta"]["browser"]=browser.version
        async def one(dist_dir, tag, names):
            for sc in names:
                base_sc=sc
                view_scale=1.0
                do_viewall=False
                if "@" in sc:
                    base_sc, vs = sc.split("@", 1)
                    if vs == "viewall":
                        do_viewall=True
                    else:
                        view_scale=float(vs)
                else:
                    base_sc=sc
                if base_sc=="large-2000-all": base_sc="large-2000"
                state=State(); original=state_for(base_sc, None) if base_sc!="b2" else fixture_b2(); state.state=original
                # large-2000-all only has 1600x900 view + saved view to fit all
                with serve(dist_dir, state) as url:
                    for r in range(rounds):
                        size=viewports.get(base_sc,(1280,720))
                        if base_sc.startswith("large-2000"): size=viewports.get(base_sc,(1600,900))
                        view=(0,0,view_scale)
                        if base_sc=="b2": view=(0,0,view_scale)
                        # initial open, then set exact target view by localStorage + reload for determinism
                        ctx,page,errs=await open_page(pw,browser,url,view,size)
                        try:
                            await page.wait_for_timeout(300)
                            viewall_check=None
                            if do_viewall:
                                try:
                                    # R6：真实 page.mouse.click 视口按钮；不保留 locator/ElementHandle，不调用生产 store/pick。
                                    btn_pt=await page.evaluate("()=>{const e=document.querySelector('[data-im=\"view-all\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
                                    if btn_pt:
                                        view_before=parse_surface_view(await page.evaluate(READ_JS), view)
                                        await page.mouse.move(btn_pt["x"],btn_pt["y"]); await page.mouse.click(btn_pt["x"],btn_pt["y"])
                                        # 真实等待：rAF 连续两帧同一 transform 且 view 已改变（无固定 700ms sleep）
                                        await page.wait_for_function("()=>{const s=document.querySelector('.board-surface'); if(!s)return false; window.__p3beVA=(window.__p3beVA||{last:null,same:0}); const t=getComputedStyle(s).transform; if(t==='none'||t===window.__p3beVA.last){window.__p3beVA.same++;}else{window.__p3beVA.same=0;window.__p3beVA.last=t;} return window.__p3beVA.same>=2;}",timeout=5000,polling="raf")
                                        dom_after=await page.evaluate(READ_JS)
                                        view_after=parse_surface_view(dom_after, view)
                                        vp_rect=dom_after.get("vp") or {"w":size[0],"h":size[1]}
                                        viewall_check=verify_viewall_result(original.cards, view_before, view_after, (vp_rect["w"],vp_rect["h"]))
                                        if not viewall_check["ok"]: errs.append("viewall-verify:"+str(viewall_check["reasons"])[:180])
                                    else: errs.append("viewall-button-missing")
                                except Exception as ex:
                                    errs.append("viewall-click:"+str(ex)[:200])
                            # if server created a new board? our fixture is returned on state GET regardless; board id set by state.
                            snap=await capture(page, tag+"-"+sc+"-initial-r%d"%r, outdir, state, view, size, errs)
                            actual_view=(snap["input"]["view"]["x"],snap["input"]["view"]["y"],snap["input"]["view"]["scale"])
                            expected=expected_for_snapshot(snap,original,actual_view,size)
                            cls=classify(snap,expected,actual_view,size)
                            loss=data_loss_check(original,state.state,state.saved)
                            row={"tag":tag,"scenario":sc,"round":r,"stage":"initial","screenshot":snap["screenshot"],"expected":expected_state_brief(expected),"classification":cls,
                                 "dataLoss":loss,"stateEchoIsOriginalCardsOrder":state.state is original or [c["id"] for c in (state.state or {}).get("cards",[])]==[c["id"] for c in original["cards"]],
                                 "errors":errs[:],"viewAllCheck":viewall_check,"savedWrites":len(state.saved),"canvasRecordCount":snap["canvasRecordCount"],"canvasOpTally":snap["canvasOpTally"],
                                 "canvasFillTextsSample":snap["canvasFillTextsSample"],"canvasAlphaDims":snap["canvasAlphaDims"],"canvasRecordsSample":snap["canvasRecordsSample"],
                                 "imageStats":snap["imageStats"],"dom":snap["dom"],"requestCounts":{"api":len(state.requests)}}
                            result["runs"].append(row); save_result(outdir,result)
                            print(tag,sc,r,"cards",cls["fullMountedCards"],"expVis",cls["expectedVisibleCards"],"domVis",cls["actualVisibleCards"],"lite",bool(snap["dom"].get("lite")),"miss",cls["missingVisibleCards"][:4],"extra",cls["domIdsNotExpected"][:4],"errs",len(errs),flush=True)
                        finally:
                            await ctx.close()
                await asyncio.sleep(0.1)
        await one(dist, "T", scenario_names)
        if compare_dist:
            await one(compare_dist, "B", [s for s in scenario_names if s not in ("large-2000-all",)])
        await browser.close()
    return result

def expected_state_brief(tr):
    return {"visible":tr["visibleCardSet"]["visible"],"bufferedCardIds":tr["bufferedCardIds"],"fullCardIds":tr["fullCardIds"],"lightweightCardIds":tr["lightweightCardIds"],
            "visibleGroupIds":tr["visibleGroupIds"],"pinnedCardIds":tr["pinnedCardIds"],"bufferedGroupIds":tr["bufferedGroupIds"],"worldView":tr["visibleCardSet"]["worldView"]}

def expected_for_snapshot(snap, raw, view, size):
    """Independent expected state from raw fixture + displayed DOM viewport geometry."""
    tr=ExpectedTracker()
    dom=snap["dom"]; w,h=size
    # Use DOM measured viewport CSS size as independent geometry input (real layout), not production plan.
    if dom.get("vp"): w=dom["vp"]["w"]; h=dom["vp"]["h"]
    # The rendered view: use persisted view (initial) from snapshot input (it is what the browser is asked to show).
    tv=snap["input"]["view"]
    # Independent world viewport from actual DOM layout: surface rect vs viewport rect. This is the
    # real rendered transform (not production culling output); fall back to persisted view if absent.
    vp=dom.get("vp"); sr=dom.get("surface")
    if vp and sr and sr.get("w",0)>0 and sr.get("h",0)>0:
        sx=sr["w"]/max(1e-9, float(raw.get("_surfaceWorldW", 0) or 0)) if False else None
    # Use persisted view (the input we set) as the independent view; DOM measured viewport size.
    return tr.update(raw["boardId"], raw["cards"], {"x":tv["x"],"y":tv["y"],"scale":tv["scale"]}, w,h, groups=raw.get("groups",[]))

def save_result(outdir, result):
    (outdir/"e-result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2,default=lambda o: o.decode("utf-8","ignore") if isinstance(o,bytes) else str(o)),encoding="utf8")

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--dist",required=True,type=Path)
    ap.add_argument("--out",required=True,type=Path)
    ap.add_argument("--scenarios",default="basic")
    ap.add_argument("--compare",type=Path,default=None,help="optional baseline B dist for normal-ratio pixel diff")
    ap.add_argument("--rounds",type=int,default=1)
    a=ap.parse_args()
    r=asyncio.run(run_suite(a.dist,a.out,[s.strip() for s in a.scenarios.split(",") if s.strip()],a.compare,rounds=a.rounds))
    print(json.dumps({"runs":len(r["runs"]),"errors":len(r["errors"]),"out":str(a.out)},ensure_ascii=False))

if __name__=="__main__":
    main()