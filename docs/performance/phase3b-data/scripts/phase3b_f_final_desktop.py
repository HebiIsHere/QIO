# -*- coding: utf-8 -*-
"""Phase 3B final lightweight Windows desktop acceptance: real Tauri Release + WebView2 + isolated data.

Reuses the previously verified TauriSession (phase3b_f_desktop) and real backend/gateway endpoints.
No browser result is ever labelled desktop. No user data/model config is read or written. No other QIO
instance is closed. Each W1/W2 is a fresh process in its own local evidence directory; all process cleanup
uses the exact PID tree created by this run (never by image name).
"""
from __future__ import annotations
import argparse, datetime, hashlib, json, os, platform, re, shutil, sys, time, traceback, urllib.parse, urllib.request
from pathlib import Path
import psutil

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase3b_f_runtime as R
import phase3b_f_fixtures as FX
import phase3b_f_closeout_fixtures as FF
import phase3b_f_attachments as Attach
import phase3b_f_core as CORE
import phase3b_f_lightweight as LW

EXE_SHA = "4b29ad436c17441ad868255693e2a08fcdce586f7620d5dcdac569e11e9ec4d5"
SIDECAR_SHA = "d3bbe07ce6b0d23633cd5d43b31119f624b8ea236f5b712eb9014197f6298df5"
T_PROD_SHA = "89f66129c08367a5ff62e3e0a226d54547c47ce5"
DEFAULT_NATIVE = Path(r"D:/qio-dev/QIO_Phase3B_Closeout/build/native-T")
DEFAULT_MODEL = Path(r"D:/qio-dev/worktrees/qio-p3b-f/.evidence/phase3b-f/runtime/model-cache/bge-small-zh-v1.5")
SCREENSHOT_BUDGET = 6


def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""): h.update(c)
    return h.hexdigest()


def write_json(path, obj):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp"); tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8"); os.replace(tmp, path)


def resources_brief():
    mem = psutil.virtual_memory()
    return {"at": now_iso(), "cpuPercent": psutil.cpu_percent(interval=0.15), "memory": {"totalBytes": mem.total, "availableBytes": mem.available, "usedPercent": mem.percent}, "logicalCpuCount": psutil.cpu_count(), "platform": platform.platform(), "platformVersion": platform.version()}


def other_qio_processes(ours=None):
    names = {"qio.exe", "qio-t.exe", "qio-b.exe", "qio-backend.exe"}
    out = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info.get("name") or "").lower() in names and p.pid != os.getpid() and (ours is None or p.pid not in ours):
                out.append({"pid": p.pid, "name": p.info.get("name")})
        except (psutil.NoSuchProcess, psutil.AccessDenied): pass
    return out


def ownership_tree(root_pid):
    try:
        root = psutil.Process(root_pid)
        rows = []
        for p in [root] + root.children(recursive=True):
            try: rows.append({"pid": p.pid, "ppid": p.ppid(), "name": p.name(), "createTime": p.create_time()})
            except (psutil.NoSuchProcess, psutil.AccessDenied): pass
        return rows
    except (psutil.NoSuchProcess, psutil.AccessDenied): return []


def cleanup_owned(root_pid, known_tree, pg=None, timeout_s=12):
    """Stop the exact process tree created by this scenario; verify exit; only then release local refs.
    TauriSession.stop() already calls terminate/kill on the root tree; this adds a verified post-check for
    known children that may have been re-parented after the shell exits."""
    detail = {"knownTree": known_tree, "rootPid": root_pid, "actions": [], "remaining": []}
    try:
        if pg and hasattr(pg, "proc") and pg.proc is not None:
            pg.stop(); detail["actions"].append("session.stop() called (browser/CDP closed then owned tree terminated)")
    except Exception as ex:
        detail["actions"].append("session.stop error: " + str(ex)[:200])
    deadline = time.monotonic() + timeout_s
    me = os.getpid()
    while time.monotonic() < deadline:
        alive = []
        for row in known_tree:
            pid = int(row["pid"])
            if pid == me: continue
            try:
                p = psutil.Process(pid)
                if abs(p.create_time() - float(row.get("createTime", 0))) < 0.05 and p.status() != psutil.STATUS_ZOMBIE:
                    alive.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if not alive: break
        for p in alive:
            try: p.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied): pass
        time.sleep(0.4)
    # last bounded kill for owned processes only if still alive
    for row in known_tree:
        try:
            p = psutil.Process(int(row["pid"]));
            if abs(p.create_time() - float(row.get("createTime", 0))) < 0.05 and p.status() != psutil.STATUS_ZOMBIE:
                p.kill(); detail["actions"].append("owned pid killed: %d %s" % (p.pid, row.get("name")))
        except (psutil.NoSuchProcess, psutil.AccessDenied): pass
    time.sleep(0.3)
    for row in known_tree:
        try:
            p = psutil.Process(int(row["pid"]));
            if abs(p.create_time() - float(row.get("createTime", 0))) < 0.05 and p.status() != psutil.STATUS_ZOMBIE: detail["remaining"].append({"pid": p.pid, "name": p.name()})
        except (psutil.NoSuchProcess, psutil.AccessDenied): pass
    detail["allOwnedPidsExited"] = not detail["remaining"]
    return detail


def prepare_runtime(native_dir, out, model_src):
    native_dir = Path(native_dir).resolve(); out = Path(out).resolve()
    exe_src = native_dir / "qio-T.exe"; sidecar_src = native_dir / "qio-backend.exe"
    if not exe_src.is_file() or not sidecar_src.is_file(): raise RuntimeError("native-T qio-T.exe/qio-backend.exe not found: " + str(native_dir))
    if sha256(exe_src) != EXE_SHA: raise RuntimeError("native-T exe SHA mismatch: " + sha256(exe_src))
    if sha256(sidecar_src) != SIDECAR_SHA: raise RuntimeError("native-T sidecar SHA mismatch: " + sha256(sidecar_src))
    runroot = out / "isolated-app"; runroot.mkdir(parents=True, exist_ok=True)
    # Copy the runtime family away from the built artifact so launching never writes lease files into native-T.
    for name in ("qio-T.exe", "qio-backend.exe", "qio-uninstall-helper.exe", "qio-update-helper.exe", "models.json"):
        src = native_dir / name
        if src.is_file():
            dst = runroot / name
            if not dst.is_file() or dst.stat().st_size != src.stat().st_size or sha256(dst) != sha256(src): shutil.copy2(src, dst)
    src_py = native_dir / "python-runtime"; dst_py = runroot / "python-runtime"
    if not dst_py.exists(): shutil.copytree(src_py, dst_py)
    if sha256(runroot / "qio-T.exe") != EXE_SHA or sha256(runroot / "qio-backend.exe") != SIDECAR_SHA: raise RuntimeError("isolated copy hash mismatch")
    # Stage the read-only model cache in the isolated run-evidence; TauriSession.start copies it into each fresh data dir.
    cache = R.EVIDENCE / "runtime" / "model-cache" / "bge-small-zh-v1.5"; cache.mkdir(parents=True, exist_ok=True)
    mdl = Path(model_src)
    if not (mdl / "model.onnx").is_file(): raise RuntimeError("model cache source missing model.onnx: " + str(mdl))
    for f in mdl.iterdir():
        if f.is_file():
            dst = cache / f.name
            if not dst.is_file() or dst.stat().st_size != f.stat().st_size: shutil.copy2(f, dst)
    if not (cache / "model.onnx").is_file(): raise RuntimeError("model cache staging failed")
    return {"exe": str(runroot / "qio-T.exe"), "sha256": EXE_SHA, "sidecar": str(runroot / "qio-backend.exe"), "sidecarSha256": SIDECAR_SHA, "sourceNative": str(native_dir), "isolatedAppDir": str(runroot), "modelCacheSource": str(mdl), "modelCacheStaged": str(cache)}


def json_state(sess, bid):
    return sess.req("/api/interactive/boards/%s/state" % bid).get("state") or {}


def digest(state):
    return FX.semantic_digest(state)["semanticSha256"]


def position(c):
    return {k: c.get(k) for k in ("x", "y", "w", "h")} if isinstance(c, dict) else None


def state_brief(state):
    return {"count": len(state.get("cards", [])), "groupCount": len(state.get("groups", [])), "linkCount": len(state.get("links", [])), "semanticSha256": digest(state)}


def card_brief(c):
    if not isinstance(c, dict): return None
    content = str(c.get("content") or "")
    return {"id": c.get("id"), "kind": c.get("kind"), "x": c.get("x"), "y": c.get("y"), "w": c.get("w"), "h": c.get("h"), "folded": c.get("folded"), "deleted": c.get("deleted"), "contentLength": len(content), "contentPrefix": content[:100], "contentSha256": hashlib.sha256(content.encode("utf-8")).hexdigest(), "metaName": (c.get("meta") or {}).get("name")}


def upload_materials(sess, specs, files_dir):
    """Real /api/attachments/upload to the isolated desktop backend. Only local deterministic synthetic fixtures."""
    created = {}; failed = {}
    for group in ("images", "files"):
        for item in specs.get(group, []):
            try:
                raw = (Path(files_dir) / item["file"]).read_bytes()
                headers = {"X-QIO-Name": urllib.parse.quote(item["name"]), "X-QIO-Source-Kind": "browser_upload"}
                req = urllib.request.Request("http://127.0.0.1:%d/api/attachments/upload" % sess.api["port"], data=raw, headers={"Authorization": "Bearer " + sess.api["token"], "Content-Type": "application/octet-stream", **headers}, method="POST")
                with urllib.request.urlopen(req, timeout=40) as r: res = json.loads(r.read())
                att = res.get("attachment") or res.get("att") or res
                created[item["key"]] = {"id": att.get("id"), "version": att.get("version") or item.get("version") or 1, "state": att.get("state"), "kind": att.get("kind"), "name": item["name"]}
            except Exception as ex: failed[item["key"]] = str(ex)[:350]
    out = {"images": [], "files": []}
    for group in ("images", "files"):
        for item in specs.get(group, []):
            c = created.get(item["key"])
            if not c or not c.get("id"): continue
            out[group].append({"key": item["key"], "name": item["name"], "attachmentId": c["id"], "version": c.get("version") or 1, "size": (Path(files_dir) / item["file"]).stat().st_size, "ok": True})
    return out, {"created": created, "failed": failed}


def read_ui(page):
    return page.evaluate(r"""() => {
      const vp=document.querySelector('.board-viewport'); const sf=document.querySelector('.board-surface');
      const rect=(el)=>{if(!el)return null;const r=el.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,left:r.left,top:r.top,right:r.right,bottom:r.bottom};};
      const cards=[...document.querySelectorAll('article[data-im="card"][data-card-id]')].map(e=>({id:e.getAttribute('data-card-id'),state:e.getAttribute('data-card-state'),classes:e.className,selected:e.classList.contains('selected'),rect:rect(e),text:(e.innerText||'').replace(/\s+/g,' ').slice(0,240)}));
      const lite=document.querySelector('canvas[data-im="board-lite-canvas"]');
      const surf=sf?getComputedStyle(sf).transform:null;
      return {href:location.href,hash:location.hash,boardVisible:!!(vp&&sf),viewport:rect(vp),surface:rect(sf),transform:surf,fullCards:cards,domCards:cards.length,
        selected:cards.filter(c=>c.selected).map(c=>c.id),litePresent:!!lite,litePainted:lite?Number(lite.dataset.liCardCount||0):0,liteAriaHidden:lite?lite.getAttribute('aria-hidden'):null,litePointerEvents:lite?getComputedStyle(lite).pointerEvents:null,
        nodes:document.querySelectorAll('*').length,viewAllControl:!![...document.querySelectorAll('[data-im="view-all"],[data-im="board-more-view-all"]')].find(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0;}),
        bodyText: (document.body.innerText||'').replace(/\s+/g,' ').slice(0,160)};
    }""")


def view_of(dom):
    if not isinstance(dom, dict) or not dom.get("transform") or dom.get("transform") == "none": return None
    try:
        v = LW.K.parse_surface_transform(dom["transform"]); return {"x": v["x"], "y": v["y"], "scale": v["scale"]}
    except Exception: return None


def store_selection(page):
    try:
        return page.evaluate(r"""() => { try { const root=document.querySelector('#app')||document.querySelector('[data-v-app]'); const app=root&&root.__vue_app__; const pinia=app&&app.config.globalProperties.$pinia; const s=pinia&&pinia._s&&pinia._s.get('interactive'); if(!s) return null; const b=s.board; const sel=b&&(b.selection||(b.value&&b.value.selection)); return Array.isArray(sel)?sel.slice():null; } catch(e){ return null; } }""")
    except Exception: return None


def visible_button_point(page, selectors, text=None):
    return page.evaluate(r"""(a) => {
      let els=[]; for(const s of a.selectors){els=[...document.querySelectorAll(s)]; if(els.length) break;}
      if(!els.length&&a.text) els=[...document.querySelectorAll('button,[role="button"]')].filter(e=>((e.innerText||e.textContent||'').includes(a.text)));
      for(const e of els){ const r=e.getBoundingClientRect(); const cs=getComputedStyle(e); if(r.width<2||r.height<2||r.bottom<=0||r.right<=0||r.top>=innerHeight||r.left>=innerWidth||cs.visibility==='hidden'||cs.display==='none'||cs.opacity==='0') continue; const x=r.left+r.width/2,y=r.top+r.height/2; const hit=document.elementFromPoint(x,y); if(hit&&(hit===e||e.contains(hit)||hit.contains(e))) return {x,y,rect:{left:r.left,top:r.top,width:r.width,height:r.height},im:e.getAttribute('data-im'),mode:e.getAttribute('data-target-mode'),text:(e.innerText||'').replace(/\s+/g,' ').slice(0,60)};
      } return null;
    }""", {"selectors": list(selectors), "text": text})


def mouse_click(page, pt, wait=60, double=False):
    page.mouse.move(pt["x"], pt["y"]); page.wait_for_timeout(25)
    if double: page.mouse.dblclick(pt["x"], pt["y"], delay=70)
    else: page.mouse.click(pt["x"], pt["y"])
    if wait: page.wait_for_timeout(wait)


def click_button(page, selectors, text=None):
    pt = visible_button_point(page, selectors, text)
    if not pt: raise RuntimeError("visible button not found: %r %r" % (selectors, text))
    mouse_click(page, pt, wait=120); return pt


def blank_point(page):
    return page.evaluate(r"""() => { const vp=document.querySelector('.board-viewport'); if(!vp)return null; const r=vp.getBoundingClientRect(); for(let y=r.top+12;y<r.bottom-10;y+=9){for(let x=r.left+12;x<r.right-10;x+=9){const e=document.elementFromPoint(x,y); if(e&&(e===vp||(e.classList&&e.classList.contains('board-surface')))) return {x,y};}} return null; }""")


def blank_point_right(page):
    return page.evaluate(r"""() => { const vp=document.querySelector('.board-viewport'); if(!vp)return null; const r=vp.getBoundingClientRect(); for(let y=r.top+12;y<r.bottom-10;y+=9){for(let x=r.right-12;x>r.left+10;x-=9){const e=document.elementFromPoint(x,y); if(e&&(e===vp||(e.classList&&e.classList.contains('board-surface')))) return {x,y};}} return null; }""")


def get_state_for_ui(sess, bid):
    st = json_state(sess, bid); return st


def card_client_point(card, view, vp):
    return {"x": vp["left"] + view["x"] + (float(card["x"]) + float(card["w"]) * 0.5) * view["scale"], "y": vp["top"] + view["y"] + (float(card["y"]) + float(card["h"]) * 0.5) * view["scale"]}


def find_lite_target(page, state, dom, *, prefer_id=None):
    view = view_of(dom); vp = dom.get("viewport")
    if not view or not vp: return None
    full_ids = {c["id"] for c in dom.get("fullCards", [])}
    collapsed = set()
    for g in state.get("groups", []):
        if g.get("collapsed"):
            collapsed.update(str(x) for x in g.get("members", []))
    rows = []
    for c in state.get("cards", []):
        if c.get("deleted") or c.get("hidden") or c.get("folded"): continue
        if str(c.get("id")) in collapsed or str(c.get("id")) in full_ids: continue
        rows.append(c)
    if prefer_id: rows.sort(key=lambda c: 0 if c.get("id") == prefer_id else 1)
    for c in rows:
        x = vp["left"] + view["x"] + (float(c["x"]) + float(c["w"]) * 0.5) * view["scale"]
        y = vp["top"] + view["y"] + (float(c["y"]) + float(c["h"]) * 0.5) * view["scale"]
        if not (vp["left"] + 10 <= x <= vp["right"] - 10 and vp["top"] + 10 <= y <= vp["bottom"] - 10): continue
        hit = page.evaluate(r"""(p)=>{const e=document.elementFromPoint(p.x,p.y); if(!e)return {kind:'none'}; const a=e.closest&&e.closest('article[data-im="card"][data-card-id]'); if(a)return {kind:'card',id:a.getAttribute('data-card-id')}; const tag=e.tagName; const cls=typeof e.className==='string'?e.className:(e.getAttribute&&e.getAttribute('class'))||''; if(e.classList&&(e.classList.contains('board-viewport')||e.classList.contains('board-surface')||e.classList.contains('board-lite-layer'))) return {kind:'viewport',tag}; return {kind:'other',tag,im:e.getAttribute&&e.getAttribute('data-im'),cls:String(cls).slice(0,80)};}""", {"x": x, "y": y})
        # Only a real board viewport/surface/canvas hit is a valid lite-card point. Any overlay (toolbar, input,
        # toast, group header, another full card) is rejected; never click through a covering HUD.
        if hit.get("kind") not in ("viewport", "canvas"): continue
        return {"id": c.get("id"), "kind": c.get("kind"), "clientX": x, "clientY": y, "scale": view["scale"], "view": view, "beforePosition": position(c), "hit": hit, "rawCard": card_brief(c)}
    return None


def find_dom_edit_target(page, state, dom):
    raw = {c["id"]: c for c in state.get("cards", [])}
    by_rect = []
    for a in dom.get("fullCards", []):
        c = raw.get(a["id"])
        if not isinstance(c, dict) or c.get("deleted") or c.get("hidden") or c.get("folded") or c.get("kind") not in ("text", "reply"): continue
        r = a.get("rect") or {}
        if r.get("w", 0) < 80 or r.get("h", 0) < 50: continue
        x = r["x"] + r["w"] * 0.5; y = r["y"] + r["h"] * 0.44
        hit = page.evaluate(r"""(p)=>{const e=document.elementFromPoint(p.x,p.y); if(!e)return {kind:'none'}; const a=e.closest&&e.closest('article[data-im="card"][data-card-id]'); if(!a)return {kind:'outside',tag:e.tagName,cls:String(e.className||'').slice(0,80)}; if(e.closest('button,a,input,textarea,select,[role="button"],[role="menuitem"],[data-im="card-toolbar"]')) return {kind:'control',tag:e.tagName,im:e.getAttribute('data-im')}; return {kind:'cardbody',tag:e.tagName,im:e.getAttribute('data-im'),inside:a.getAttribute('data-card-id')};}""", {"x": x, "y": y})
        if hit.get("kind") != "cardbody" or hit.get("inside") != a["id"]: continue
        by_rect.append({"cardId": a["id"], "kind": c.get("kind"), "clientX": x, "clientY": y, "rect": r, "uiState": a.get("state")})
    # Prefer text cards over replies and selected/nonselected irrelevant.
    by_rect.sort(key=lambda x: (0 if x["kind"] == "text" else 1, x["clientY"], x["clientX"]))
    return by_rect[0] if by_rect else None


def dom_card_point(page, card_id):
    dom = read_ui(page)
    for a in dom.get("fullCards", []):
        if a["id"] == card_id:
            r = a["rect"]; x = r["x"] + r["w"] * 0.5; y = r["y"] + r["h"] * 0.5
            hit = page.evaluate(r"""(p)=>{const e=document.elementFromPoint(p.x,p.y); if(!e)return null; const a=e.closest&&e.closest('article[data-im="card"][data-card-id]'); if(a) return {kind:'card',id:a.getAttribute('data-card-id')}; if(e.closest('button,a,input,textarea,[role="button"],[role="menuitem"],[data-im="card-toolbar"]')) return {kind:'control'}; return {kind:'blank',cls:String(e.className||'').slice(0,80)};}""", {"x": x, "y": y})
            return {"x": x, "y": y, "rect": r, "hit": hit, "state": a.get("state"), "selected": a.get("selected"), "classes": a.get("classes")}
    return None


def drag_dom_card_graded(page, card_id, dx, dy, steps=10):
    p = dom_card_point(page, card_id)
    if not p: return {"ok": False, "reason": "card not mounted in DOM"}
    x0, y0 = p["x"], p["y"]
    page.mouse.move(x0, y0); page.wait_for_timeout(30); page.mouse.down(); page.wait_for_timeout(20)
    for i in range(1, steps + 1):
        page.mouse.move(x0 + dx * i / steps, y0 + dy * i / steps); page.wait_for_timeout(16)
    page.mouse.up(); page.wait_for_timeout(350)
    return {"ok": True, "cardId": card_id, "start": {"x": x0, "y": y0}, "clientDelta": [dx, dy], "steps": steps, "hit": p.get("hit"), "selectedBefore": p.get("selected")}


def wheel_until(page, point, delta_y, predicate, max_steps=20):
    page.mouse.move(point["x"], point["y"]); page.wait_for_timeout(30)
    seq = []
    for _ in range(max_steps):
        page.mouse.wheel(0, delta_y); page.wait_for_timeout(75)
        dom = read_ui(page); view = view_of(dom); seq.append(view)
        if predicate(view, dom): break
    page.wait_for_timeout(250)
    return seq


def poll_backend_until(sess, bid, predicate, timeout_s=14.0, pump_ms=180):
    t0 = time.monotonic(); last = None
    while time.monotonic() - t0 < timeout_s:
        try:
            st = json_state(sess, bid); last = st
            if predicate(st): return {"reached": True, "waitedMs": round((time.monotonic() - t0) * 1000, 1), "state": st, "seq": sess.req("/api/interactive/boards/%s/state" % bid).get("seq")}
        except Exception as ex: last = {"error": str(ex)[:160]}
        sess.page.wait_for_timeout(pump_ms)
    return {"reached": False, "waitedMs": round((time.monotonic() - t0) * 1000, 1), "state": last}


def poll_ui(page, predicate, timeout_s=15.0, pump_ms=120, arg=None):
    t0 = time.monotonic(); last = None
    while time.monotonic() - t0 < timeout_s:
        try:
            last = predicate()
            if last: return last
        except Exception: last = None
        page.wait_for_timeout(pump_ms)
    return last


def screenshot(sess, path):
    info = sess.screenshot(path); return info


def summarize_ui(dom):
    return {"visibleFullCards": dom.get("domCards"), "selected": dom, "litePresent": dom.get("litePresent"), "litePaintedCount": dom.get("litePainted"), "nodes": dom.get("nodes"), "view": None}


def stage_result(result, stage, ex):
    result.setdefault("errors", []).append({"stage": stage, "error": str(ex)[:700], "traceback": traceback.format_exc()[-2500:]})
    result["ok"] = False


def resource_snapshot(sess, out, label):
    import phase3b_f_desktop as FD
    res = {"label": label, "at": now_iso(), "processes": FD.process_snapshot(sess.proc.pid), "jsHeap": None, "heapUsage": None, "domCounters": None, "cdpMetricsSelected": None}
    try: res["heapUsage"] = sess.heap()
    except Exception as ex: res["heapUsage"] = {"error": str(ex)[:120]}
    try: res["domCounters"] = sess.dom()
    except Exception as ex: res["domCounters"] = {"error": str(ex)[:120]}
    try:
        m = sess.metrics(); res["cdpMetricsSelected"] = {k: m.get(k) for k in ("Nodes", "JSEventListeners", "JSHeapUsedSize", "JSHeapTotalSize", "Documents", "Frames")}
    except Exception as ex: res["cdpMetricsSelected"] = {"error": str(ex)[:120]}
    try: res["uiDomNodes"] = sess.page.evaluate("() => document.querySelectorAll('*').length")
    except Exception as ex: res["uiDomNodes"] = None
    try: res["gpuRelatedAvailable"] = sess.page.evaluate(r"""()=>{try{const c=document.createElement('canvas');const gl=c.getContext('webgl');if(!gl)return {webgl:false};const ext=gl.getExtension('WEBGL_debug_renderer_info');return {webgl:true,vendor:ext?gl.getParameter(ext.UNMASKED_VENDOR_WEBGL):gl.getParameter(gl.VENDOR),renderer:ext?gl.getParameter(ext.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.RENDERER)};}catch(e){return {error:String(e)}}}""")
    except Exception: res["gpuRelatedAvailable"] = None
    return res

def card_records_equal(a, b):
    return all((card_by_id(b, c["id"]) or {}).get(k) == c.get(k) for c in a.get("cards", []) for k in ("kind","content","x","y","w","h","meta"))


def card_by_id(state, cid):
    return next((c for c in state.get("cards", []) if c.get("id") == cid), None)


def wait_view_ready(sess, expect_low=False):
    page = sess.page
    page.wait_for_function("() => !!document.querySelector('.board-surface')", timeout=30000)
    page.wait_for_timeout(350)
    return read_ui(page)


def discover_board_id(sess):
    page = sess.page
    entries = page.evaluate("() => performance.getEntriesByType('resource').map(e=>e.name).filter(n=>n.includes('/api/interactive/boards/')&&n.endsWith('/state'))")
    ids = []; 
    for u in entries:
        m = re.search(r"/api/interactive/boards/([^/]+)/state", u)
        if m and m.group(1) not in ids: ids.append(m.group(1))
    return next((x for x in ids if x != "board_default"), ids[0] if ids else None)


def enter_interactive(sess, first=True):
    page = sess.page; tp = None
    if first:
        # Fresh isolated desktop backend may show the first-run wizard; close it only by a real UI click on its close button.
        close = visible_button_point(page, ['.onboarding-close', '[aria-label="关闭首次引导"]'])
        if close:
            mouse_click(page, close, wait=300)
    tp = click_button(page, ['[data-target-mode="interactive"]'], "互动模式")
    page.wait_for_function("() => !!document.querySelector('.board-surface')", timeout=30000)
    page.wait_for_timeout(600)
    return tp


def wait_edit_saved(sess, bid, cid, suffix, timeout=12.0):
    return poll_backend_until(sess, bid, lambda st: suffix in str((card_by_id(st, cid) or {}).get("content", "")), timeout_s=timeout, pump_ms=200)


def finish_by_ui(page, finish_hint=True):
    tb = visible_button_point(page, ['[data-im="card-toolbar"] [data-im="card-icon-edit"]', '[data-im="card-icon-edit"]', '[data-im="card-toolbar"] button[aria-label="完成编辑"]'], None)
    if tb:
        mouse_click(page, tb, wait=300); return {"clicked": True, "control": tb}
    return {"clicked": False}


def type_into_editor(page, editor, new_content):
    mouse_click(page, editor, wait=80)
    page.keyboard.press("Control+A"); page.wait_for_timeout(60)
    page.keyboard.insert_text(new_content); page.wait_for_timeout(260)
    return True


def edit_visible_card(sess, bid, state_before, ui_before, suffix):
    page = sess.page
    target = find_dom_edit_target(page, state_before, ui_before)
    if not target: raise RuntimeError("no real editable text/reply card visible in DOM")
    cid = target["cardId"]; old = card_by_id(state_before, cid) or {}
    old_content = str(old.get("content") or "")
    page.mouse.move(target["clientX"], target["clientY"]); page.wait_for_timeout(30)
    page.mouse.dblclick(target["clientX"], target["clientY"], delay=70); page.wait_for_timeout(500)
    ui_edit = read_ui(page); card_ui = next((c for c in ui_edit.get("fullCards", []) if c["id"] == cid), {})
    editor = page.evaluate(r"""() => { const e=document.querySelector('[data-im="card-editor"]'); if(!e)return null; const r=e.getBoundingClientRect(); if(r.width<2||r.height<2) return null; return {x:r.left+Math.min(60,Math.max(6,r.width/2)),y:r.top+Math.min(20,Math.max(6,r.height/2)),tag:e.tagName,im:e.getAttribute('data-im')||'',editable:e.isContentEditable}; }""")
    ed = {"target": target, "uiBefore": {"fullCards": ui_before.get("domCards")}, "uiAfterDblclick": {"state": card_ui.get("state"), "bodyHasEditing": "editing" in ui_edit.get("bodyText", ""), "domCards": ui_edit.get("domCards")}, "editor": editor}
    if not editor or card_ui.get("state") != "editing":
        # Fallback real explicit tool-bar edit: select at point then click visible card toolbar edit button.
        mouse_click(page, {"x": target["clientX"], "y": target["clientY"]}, wait=180)
        eb = visible_button_point(page, ['[data-im="card-toolbar"] [data-im="card-icon-edit"]', '[data-im="card-icon-edit"]'])
        if eb:
            ed["explicitEditButton"] = eb; mouse_click(page, eb, wait=350)
            ui_edit = read_ui(page); card_ui = next((c for c in ui_edit.get("fullCards", []) if c["id"] == cid), {})
            editor = page.evaluate(r"""() => { const e=document.querySelector('[data-im="card-editor"]'); if(!e)return null; const r=e.getBoundingClientRect(); if(r.width<2||r.height<2) return null; return {x:r.left+Math.min(60,Math.max(6,r.width/2)),y:r.top+Math.min(20,Math.max(6,r.height/2)),tag:e.tagName,im:e.getAttribute('data-im')||'',editable:e.isContentEditable}; }""")
            ed["editorAfterExplicit"] = editor; ed["uiAfterExplicit"] = {"state": card_ui.get("state"), "editable": editor and editor.get("editable")}
    if not editor or card_ui.get("state") != "editing": raise RuntimeError("real editor did not open: " + json.dumps(ed, ensure_ascii=False)[:500])
    # Local content suffix; keep overall short, but preserve a visible prefix so UI can render it. For long state contents use 140 chars prefix (kind remains text/reply).
    new_content = (old_content[:180].rstrip() + suffix).strip()
    type_into_editor(page, editor, new_content)
    ed["oldContentLength"] = len(old_content); ed["typedSuffix"] = suffix; ed["newContentLength"] = len(new_content)
    try:
        typed_now = page.evaluate(r"""() => { const e=document.querySelector('[data-im="card-editor"]'); if(!e)return null; return {tag:e.tagName, text:(e.value!==undefined?e.value:e.innerText||'').slice(0,260), editable:e.isContentEditable}; }""")
        ed["editorAfterTyping"] = typed_now
    except Exception as ex: ed["editorAfterTypingError"] = str(ex)[:160]
    # Finish edit through real toolbar button when visible; for text cards the toolbar is hidden while editing by design,
    # so the real completion path is Escape on the focused editor (@escape="finishEdit") or clicking blank to deselect.
    fin = finish_by_ui(page)
    ed["finishAction"] = fin
    if not fin.get("clicked"):
        page.keyboard.press("Escape"); page.wait_for_timeout(350); fin["escapePressed"] = True
    res = wait_edit_saved(sess, bid, cid, suffix, timeout=7.0)
    if not res.get("reached"):
        bp_blank = blank_point(page)
        if bp_blank:
            mouse_click(page, bp_blank, wait=350); ed["finishAction2"] = {"clickedBlank": True, "point": bp_blank}
        else:
            fin2 = finish_by_ui(page); ed["finishAction2"] = fin2
        res = wait_edit_saved(sess, bid, cid, suffix, timeout=8.0)
    ed["savedReached"] = bool(res.get("reached")); ed["savedWaitMs"] = res.get("waitedMs")
    st_after = res.get("state") if res.get("reached") else json_state(sess, bid)
    ca = card_by_id(st_after, cid) or {}
    ed["afterCard"] = card_brief(ca); ed["beforePosition"] = position(old); ed["afterPosition"] = position(ca)
    ed["wrongNewCards"] = sorted(set(c["id"] for c in st_after.get("cards", [])) - set(c["id"] for c in state_before.get("cards", [])))
    ed["contentPersisted"] = suffix in str(ca.get("content") or "")
    return ed, st_after


def open_and_seed_session(srv, data, webview, res, scenario):
    import phase3b_f_desktop as FD
    outdir = data.parent
    sess = FD.TauriSession(res["_exe"], data, webview)
    sess.start(timeout=75)
    try:
        sess.api = sess.backend_info()
        res["meta"]["backendPort"] = sess.api["port"]
        res["apiCollected"] = {"tokenPresent": bool(sess.api.get("token"))}
        res["meta"]["health"] = sess.wait_ready(60)
        wv = sess.webview_cmdline(); res["meta"]["webviewCmdline"] = wv
        m = re.search(r"--user-data-dir=([^ ]+)", wv or "")
        wvdir = m.group(1) if m else None
        res["meta"]["webviewUserDataDir"] = wvdir; res["meta"]["webviewIsolated"] = bool(wvdir and Path(wvdir).resolve().is_relative_to(Path(webview).resolve()))
        res["meta"]["isTauriRelease"] = True; res["meta"]["cdpVersion"] = sess.cdp_version; res["meta"]["webviewCommandVerified"] = "msedgewebview2.exe" in (wv or "") and "qio-T.exe" in (wv or "")
        assert res["meta"]["webviewIsolated"] and res["meta"]["webviewCommandVerified"], "WebView2 isolation/command identity check failed"
        res["meta"]["onboardingAfterSeed"] = sess.seed_fake(srv.server_port)
        sess.page.reload(wait_until="load", timeout=30000); sess.page.wait_for_function("() => document.body.innerText.length > 0", timeout=30000); sess.page.wait_for_timeout(500)
        res["pidLedger"] = {"pid": sess.proc.pid, "type": "QIO Tauri Release main", "startedAt": res["meta"]["startedAt"], "scenario": scenario, "tempDataDir": str(data), "tempWebviewDir": str(webview), "backendPort": sess.api["port"], "cdpPort": sess.port}
        enter_interactive(sess, first=True)
        bid = discover_board_id(sess)
        if not bid:
            # Sometimes the interactive route's resource timings lack the board state request due to timing; wait briefly and retry.
            sess.page.wait_for_timeout(700); bid = discover_board_id(sess)
        assert bid, "desktop active board id could not be discovered"
        res["meta"]["activeBoardId"] = bid
        res["pidLedger"]["ownedTree"] = ownership_tree(sess.proc.pid)
        return sess, bid
    except Exception:
        try: sess.stop()
        except Exception: pass
        raise


def reload_view(sess, bid, view, lite=False):
    sess.page.evaluate("(a)=>{for(const k of a.keys) localStorage.setItem('qio-board-view:'+k, JSON.stringify(a.view)); localStorage.setItem('qio-board-hint-seen','1');}", {"keys": [bid, "board_default"], "view": view})
    sess.page.reload(wait_until="load", timeout=30000)
    ui = wait_view_ready(sess)
    # wait until at least one card mount or lite count appears (bounded)
    sess.page.wait_for_timeout(350); return read_ui(sess.page)


def run_desktop_scenario(scenario, args, root_out, identity_meta, srv):
    import phase3b_f_desktop as FD
    out = Path(root_out) / scenario.lower(); out.mkdir(parents=True, exist_ok=True)
    data = out / ("data-" + scenario); webview = out / ("webview-" + scenario)
    for old in (data, webview):
        if old.exists(): shutil.rmtree(old)
    res = {"meta": {**identity_meta, "startedAt": now_iso(), "scenario": scenario, "windowsVersion": platform.version(), "os": platform.platform(), "cpuLogical": psutil.cpu_count(), "memoryTotalBytes": psutil.virtual_memory().total, "viewport": [1656, 1026]}, "_exe": identity_meta["_exe"], "steps": {}, "screenshots": [], "errors": [], "ok": False, "resources": [], "exitCleanup": None}
    sess = None; known_tree = []
    try:
        sess, bid = open_and_seed_session(srv, data, webview, res, scenario)
        known_tree = ownership_tree(sess.proc.pid); res["pidLedger"]["ownedTree"] = known_tree
        res["meta"]["viewportObserved"] = read_ui(sess.page).get("viewport")
        if scenario == "W1": run_w1_core(sess, bid, out, res)
        else: run_w2_core(sess, bid, out, res)
    except Exception as ex:
        res.setdefault("errors", []).append({"stage": "run", "error": str(ex)[:800], "traceback": traceback.format_exc()[-3000:]})
        res["ok"] = False
    finally:
        if sess is not None:
            try: known_tree = ownership_tree(sess.proc.pid) or known_tree
            except Exception: pass
            res["exitCleanup"] = cleanup_owned(sess.proc.pid, known_tree, sess)
            res["exitCleanup"]["webviewChildCountBeforeCleanup"] = sum(1 for x in known_tree if "webview" in str(x.get("name", "")).lower())
            res["exitCleanup"]["backendChildCountBeforeCleanup"] = sum(1 for x in known_tree if "qio-backend" in str(x.get("name", "")).lower())
            res["exitCleanup"]["otherQioRemaining"] = other_qio_processes(ours={int(x["pid"]) for x in known_tree})
        res.pop("_exe", None); res["meta"]["finishedAt"] = now_iso()
        try: write_json(out / ("desktop-%s.json" % scenario), res)
        except Exception: pass
    return res


def run_w1_core(sess, bid, out, res):
    page = sess.page; steps = res["steps"]
    ds = FX.make_fixedvisible(100); res["dataset"] = LW.dataset_summary(ds)
    sess.page_errors.clear(); sess.reset_board(ds, bid)
    sess.page.wait_for_timeout(200)
    ui = reload_view(sess, bid, {"x": 0, "y": 0, "scale": 1});
    # wait for the fresh 100-card board to finish mount (it is the same domain data, not a page mock)
    for _ in range(40):
        if ui.get("domCards") == 100: break
        sess.page.wait_for_timeout(160); ui = read_ui(page)
    st0 = json_state(sess, bid); v0 = view_of(ui)
    steps["enterBoard"] = {"view": v0, "domCards": ui.get("domCards"), "lite": ui.get("litePainted"), "stateCount": len(st0["cards"])}
    assert ui.get("boardVisible") and len(st0["cards"]) == 100, "W1 board or card count wrong"
    steps["cards"] = {"kinds": dict((str(k), sum(1 for c in st0["cards"] if c.get("kind") == k)) for k in sorted(set(str(c.get("kind")) for c in st0["cards"]))), "visibleDomIds": [c["id"] for c in ui["fullCards"]]}
    res["screenshots"].append(screenshot(sess, out / "w1-100-normal.png"))
    # drag real card f00001 by real mouse
    tid = "f00001"; before = card_by_id(st0, tid)
    dpx = 18.0; dpy = 0.0
    page.mouse.move(0, 0) if False else None
    drag = drag_dom_card_graded(page, tid, dpx, dpy, steps=8)
    wait_d = poll_backend_until(sess, bid, lambda s: (lambda c: c is not None and abs(c["x"] - before["x"]) > 0.5)(card_by_id(s, tid)), timeout_s=8.0, pump_ms=160)
    st1 = wait_d.get("state") or json_state(sess, bid); after = card_by_id(st1, tid); ui1 = read_ui(page); v1 = view_of(ui1)
    steps["dragCard"] = {"targetCardId": tid, "targetMode": "dom", "result": drag, "before": position(before), "after": position(after), "actualDelta": {"dx": after["x"] - before["x"], "dy": after["y"] - before["y"]}, "expectedDelta": [dpx / v0["scale"], dpy / v0["scale"]], "viewBefore": v0, "viewAfter": v1, "viewUnchanged": abs(v1["x"] - v0["x"]) < 0.5 and abs(v1["y"] - v0["y"]) < 0.5 and abs(v1["scale"] - v0["scale"]) < 1e-6, "saved": bool(wait_d.get("reached")), "saveWaitMs": wait_d.get("waitedMs"), "cardCount": len(st1["cards"])}
    assert wait_d.get("reached") and abs(after["x"] - before["x"] - dpx) <= 2.5, "W1 drag movement not saved/verified"
    # zoom out to lite level via real wheel at a blank point (center of an empty area at normal zoom)
    bp = blank_point(page)
    if not bp: raise RuntimeError("W1 no blank viewport point for wheel")
    before_z = view_of(read_ui(page))
    tz = time.monotonic(); seq = wheel_until(page, bp, 150.0, lambda v, d: bool(v and v["scale"] <= 0.40), max_steps=16); ztime = round((time.monotonic() - tz) * 1000.0, 1)
    ui_low = read_ui(page); v_low = view_of(ui_low); st_low = json_state(sess, bid)
    steps["zoomOut"] = {"fromView": before_z, "toView": v_low, "wheelDeltaY": 150.0, "wheelEvents": len(seq), "elapsedMs": ztime, "domCards": [c["id"] for c in ui_low.get("fullCards", [])], "litePresent": ui_low.get("litePresent"), "litePainted": ui_low.get("litePainted"), "litePointerEvents": ui_low.get("litePointerEvents"), "liteAriaHidden": ui_low.get("liteAriaHidden"), "sameCardIds": sorted(c["id"] for c in st_low["cards"]) == sorted(c["id"] for c in st0["cards"])}
    assert v_low and v_low["scale"] <= 0.40 and ui_low.get("litePainted", 0) > 0, "W1 lite layer not reached"
    res["screenshots"].append(screenshot(sess, out / "w1-100-low.png"))
    # select a real lite card using board geometry -> client CSS point from actual view (no DOM full card exists for it)
    tgt = find_lite_target(page, st_low, ui_low)
    if not tgt: raise RuntimeError("W1 no visible lite card point")
    mouse_click(page, {"x": tgt["clientX"], "y": tgt["clientY"]}, wait=300)
    ui_sel = read_ui(page); st_sel = json_state(sess, bid); store_sel = store_selection(page)
    # selection lands on the store immediately; persisted state also should update soon.
    if not (store_sel or []): sess.page.wait_for_timeout(200); ui_sel = read_ui(page); store_sel = store_selection(page)
    persisted_sel = st_sel.get("selection") or []
    sel_ok = tgt["id"] in (store_sel or persisted_sel or [c["id"] for c in ui_sel.get("fullCards", []) if c.get("selected")])
    steps["liteSelect"] = {"target": {k: tgt.get(k) for k in ("id", "clientX", "clientY", "scale")}, "piniaStoreSelection": store_sel, "uiSelectedIds": ui_sel.get("selected"), "persistedSelection": persisted_sel, "fullCardsAfter": [(c["id"], c.get("state"), c.get("selected")) for c in ui_sel.get("fullCards", [])], "litePaintedAfter": ui_sel.get("litePainted"), "verified": bool(sel_ok)}
    assert sel_ok, "W1 lite-card selection not verified in Pinia store/UI/persisted state"
    # restore normal zoom with real wheel, verify zoom in bounded
    # Restore zoom around the selected card center (not a top-left blank point, which would drift the view off-board).
    anchor_card = card_by_id(st_sel, tgt["id"]) or tgt["rawCard"]
    bp2 = card_client_point(anchor_card, view_of(ui_sel), ui_sel["viewport"])
    sz = time.monotonic(); seq2 = wheel_until(page, bp2, -150.0, lambda v, d: bool(v and v["scale"] >= 0.90), max_steps=20); z2ms = round((time.monotonic() - sz) * 1000.0, 1)
    ui_back = read_ui(page); v_back = view_of(ui_back); steps["restoreZoom"] = {"toView": v_back, "wheelEvents": len(seq2), "elapsedMs": z2ms, "domCards": ui_back.get("domCards"), "lite": ui_back.get("litePainted"), "selectedBeforeEdit": (json_state(sess, bid).get("selection") or [])}
    assert v_back and v_back["scale"] >= 0.90, "W1 could not restore normal zoom"
    # edit a real visible card at normal zoom and save
    st_pre = json_state(sess, bid); suffix = " [W1桌面保存核对]"
    ed, st_after_edit = edit_visible_card(sess, bid, st_pre, ui_back, suffix)
    steps["editSave"] = ed
    assert ed.get("contentPersisted") and ed.get("savedReached"), "W1 edit/save failed"
    # reset stale selection? not needed. conversation->interactive roundtrip via real visible mode controls
    conv_pt = click_button(page, ['[data-target-mode="conversation"]'], "对话")
    page.wait_for_function("() => !document.querySelector('.board-surface')", timeout=15000); page.wait_for_timeout(350)
    ui_conv = read_ui(page); st_conv = json_state(sess, bid)
    steps["conversation"] = {"button": conv_pt, "boardVisible": ui_conv.get("boardVisible"), "href": ui_conv.get("href"), "boardStateContentPersists": suffix in str((card_by_id(st_conv, ed["target"]["cardId"]) or {}).get("content", "")), "pageErrors": list(page.page_errors if False else sess.page_errors)[:10]}
    assert not ui_conv.get("boardVisible"), "W1 conversation mode did not unmount board"
    tp2 = click_button(page, ['[data-target-mode="interactive"]'], "互动模式")
    page.wait_for_function("() => !!document.querySelector('.board-surface')", timeout=30000); page.wait_for_timeout(650)
    ui_re = read_ui(page); st_re = json_state(sess, bid); re_card = card_by_id(st_re, ed["target"]["cardId"])
    steps["reenterBoard"] = {"button": tp2, "view": view_of(ui_re), "domCards": ui_re.get("domCards"), "contentAfterReenter": suffix in str((re_card or {}).get("content", "")), "cardCount": len(st_re.get("cards", [])), "sameIds": sorted(c["id"] for c in st_re["cards"]) == sorted(c["id"] for c in st0["cards"]), "otherCardsUnchanged": all((card_by_id(st_re, c["id"]) or {}).get("content") == c.get("content") for c in st_pre["cards"] if c["id"] != ed["target"]["cardId"]), "pageErrors": list(sess.page_errors)[:20]}
    assert re_card is not None and steps["reenterBoard"]["contentAfterReenter"] and len(st_re["cards"]) == 100, "W1 content/count wrong after reenter"
    assert not sess.page_errors, "W1 page errors: %r" % (sess.page_errors[:5],)
    res["resources"].append(resource_snapshot(sess, out, "W1-after-reenter"))
    res["summary"] = {"normalDomCards": ui.get("domCards"), "liteAtLow": ui_low.get("litePainted"), "liteSelectVerified": sel_ok, "dragSaved": bool(wait_d.get("reached")), "editPersisted": ed.get("savedReached"), "editAfterReenter": steps["reenterBoard"]["contentAfterReenter"], "sameCardCount100": len(st_re["cards"]) == 100, "wrongNewCards": ed.get("wrongNewCards"), "pageErrorCount": len(sess.page_errors), "normalWhiteScreen": not ui.get("boardVisible"), "editDurationMs": ed.get("savedWaitMs")}
    res["ok"] = bool(sel_ok and wait_d.get("reached") and ed.get("savedReached") and steps["reenterBoard"]["contentAfterReenter"] and len(st_re["cards"]) == 100 and not sess.page_errors and not ed.get("wrongNewCards"))

def drag_blank_pan(page, dx, dy, steps=8, point=None):
    bp = point or blank_point(page)
    if not bp: return {"ok": False, "reason": "no-blank-viewport-point"}
    x0, y0 = bp["x"], bp["y"]
    page.mouse.move(x0, y0); page.wait_for_timeout(30); page.mouse.down(); page.wait_for_timeout(20)
    for i in range(1, steps + 1):
        page.mouse.move(x0 + dx * i / steps, y0 + dy * i / steps); page.wait_for_timeout(16)
    page.mouse.up(); page.wait_for_timeout(250)
    return {"ok": True, "start": {"x": x0, "y": y0}, "clientDelta": [dx, dy], "steps": steps}


def run_w2_core(sess, bid, out, res):
    page = sess.page; steps = res["steps"]
    # Upload local synthetic attachments through this fresh isolated desktop backend; then same mixed layout as browser L2.
    files_dir = Attach.ensure_files(); specs = Attach.attachment_specs()
    atts, upload_meta = upload_materials(sess, specs, files_dir)
    res["attachmentUpload"] = {"createdImages": len(atts.get("images", [])), "createdFiles": len(atts.get("files", [])), "meta": upload_meta}
    if not atts.get("images") or not atts.get("files"): raise RuntimeError("W2 synthetic attachment upload failed: " + str(upload_meta)[:400])
    ds = FF.make_mixed_closeout(500, atts); ds["name"] = "L2-mixed-500"; res["dataset"] = LW.dataset_summary(ds, atts)
    sess.page_errors.clear(); sess.reset_board(ds, bid); sess.page.wait_for_timeout(150)
    tm0 = time.monotonic(); ui = reload_view(sess, bid, {"x": 0, "y": 0, "scale": 1})
    # wait for all card covers to decode and mixed board to settle (real backend app, no script DOM mutating)
    for _ in range(80):
        covers = page.evaluate(r"""() => {const imgs=[...document.querySelectorAll('article[data-im="card"] img[data-im="card-cover-img"]')]; const cs=[...document.querySelectorAll('[data-im="card-cover"][data-preview-state]')]; return {covers:imgs.length, complete:imgs.filter(i=>i.complete&&i.naturalWidth>0).length, unready:cs.filter(e=>e.getAttribute('data-preview-state')!=='ready').length, previews:cs.map(e=>e.getAttribute('data-preview-state'))};}""")
        if covers.get("covers", 0) >= 20 and covers.get("complete") == covers["covers"] and not covers.get("unready"): break
        sess.page.wait_for_timeout(150)
    ui_mount = read_ui(page); v0 = view_of(ui_mount); st0 = json_state(sess, bid)
    # vary board more enough time to settle first image ratio updates outside captured timings; record them as display facts separately
    time.sleep(0.35); st_ready = json_state(sess, bid); ui_ready = read_ui(page)
    load_info = page.evaluate(r"""() => { const s=document.querySelector('.board-viewport'); return {navigationStart: performance.timing && performance.timing.navigationStart, domContentLoaded: performance.timing && performance.timing.domContentLoadedEventEnd, load: performance.timing && performance.timing.loadEventEnd, now: performance.now()}; }""")
    steps["enterBoard"] = {"view": v0, "domCards": ui_ready.get("domCards"), "lite": ui_ready.get("litePainted"), "stateCount": len(st_ready.get("cards", [])), "resetToFirstReadableMs": round((time.monotonic() - tm0) * 1000.0, 1), "settleAfterMountMs": 1500, "pageTiming": load_info, "note": "reset-to-board-ready includes deliberate outside-test settling (>=1.5s) and must not be called production mount; use separate timing deltas only"}
    assert ui_ready.get("boardVisible") and len(st_ready["cards"]) == 500, "W2 board or 500-card state missing"
    # Check real content kinds and rendered structures.
    kinds = {}; 
    for c in st_ready["cards"]: k = str(c.get("kind") or "text"); kinds[k] = kinds.get(k, 0) + 1
    markdown_cards = sum(1 for c in st_ready["cards"] if str(c.get("kind")) == "reply" and ("#" in str(c.get("content", "")) or "|" in str(c.get("content", "")) or ">" in str(c.get("content", ""))))
    images = page.evaluate(r"""() => {const imgs=[...document.querySelectorAll('article[data-im="card"] img[data-im="card-cover-img"]')]; const cs=[...document.querySelectorAll('[data-im="card-cover"][data-preview-state]')]; const isVisible=(el)=>{const r=el.getBoundingClientRect(); return r.width>1&&r.height>1&&r.bottom>0&&r.right>0&&r.top<innerHeight&&r.left<innerWidth;}; return {coverImages:imgs.length, coversComplete:imgs.filter(i=>i.complete&&i.naturalWidth>0).length, coverDimensions:imgs.map(i=>({naturalWidth:i.naturalWidth,naturalHeight:i.naturalHeight,w:i.getBoundingClientRect().width,h:i.getBoundingClientRect().height})), readyCovers:cs.filter(e=>e.getAttribute('data-preview-state')==='ready'&&isVisible(e)).length, allPreviews:cs.map(e=>e.getAttribute('data-preview-state'))};}""")
    file_cards_in_state = sum(1 for c in st_ready["cards"] if c.get("kind") == "file")
    images_in_state = sum(1 for c in st_ready["cards"] if str((c.get("meta") or {}).get("name") or "").lower().endswith((".png", ".jpg", ".jpeg", ".webp")))
    text_bodies = page.evaluate(r"""() => { const a=[...document.querySelectorAll('article[data-im="card"]')]; return {textCards:a.filter(e=>['normal','reading','folded'].includes(e.getAttribute('data-card-state')||'')).length, markdownDom:a.filter(e=>e.querySelector('.markdown-body,[data-im="card-body"] table,[data-im="card-body"] blockquote')).length, groupElems:document.querySelectorAll('[data-im="group"][data-group-id]').length, linkElems:document.querySelectorAll('[data-im="link-layer"] g[data-link-id]').length }; }""")
    steps["contentCheck"] = {"stateKindHistogram": kinds, "markdownReplyCards": markdown_cards, "fileCards": file_cards_in_state, "imageFilenameCards": images_in_state, "visibleCoverImages": images, "markdownAndTextUi": text_bodies, "stateGroups": len(st_ready.get("groups", [])), "stateLinks": len(st_ready.get("links", [])), "attachments": atts}
    assert images.get("coverImages", 0) > 0 and images.get("coversComplete", 0) == images["coverImages"] and images.get("readyCovers", 0) > 0, "W2 visible actual image covers not ready: " + str(images)[:400]
    res["screenshots"].append(screenshot(sess, out / "w2-500-mixed-normal.png"))
    st_before_pan = json_state(sess, bid); uip0 = read_ui(page); vp0 = view_of(uip0)
    pan = drag_blank_pan(page, 42, 26, steps=7, point=blank_point_right(page))
    uip1 = read_ui(page); vp1 = view_of(uip1); st_after_pan = json_state(sess, bid)
    pst = time.monotonic(); pan_wait = poll_backend_until(sess, bid, lambda s: True, timeout_s=1.2, pump_ms=160)
    steps["pan"] = {"result": pan, "viewBefore": vp0, "viewAfter": vp1, "movedX": round(vp1["x"] - vp0["x"], 3) if vp0 and vp1 else None, "movedY": round(vp1["y"] - vp0["y"], 3) if vp0 and vp1 else None, "sameScale": bool(vp0 and vp1 and abs(vp1["scale"] - vp0["scale"]) < 1e-6), "cardIdsSame": sorted(c["id"] for c in st_before_pan["cards"]) == sorted(c["id"] for c in st_after_pan["cards"]), "selectionSame": st_before_pan.get("selection") == st_after_pan.get("selection"), "panMutatedContent": not card_records_equal(st_before_pan, st_after_pan), "panWaitMs": pan_wait.get("waitedMs")}
    assert abs(vp1["x"] - vp0["x"]) + abs(vp1["y"] - vp0["y"]) > 5 and steps["pan"]["sameScale"], "W2 pan didn't move view"
    # wheel zoom out via real mouse on blank point; record scale and lite rendering
    bp = blank_point_right(page) or {"x": 1500.0, "y": 300.0}; t_zoom = time.monotonic(); seqz = wheel_until(page, bp, 150.0, lambda v, d: bool(v and v["scale"] <= 0.40), max_steps=16); zms = round((time.monotonic() - t_zoom) * 1000.0, 1)
    uiz = read_ui(page); vz = view_of(uiz); stz = json_state(sess, bid)
    steps["zoomOut"] = {"viewAfter": vz, "wheelDeltaY": 150.0, "wheelEvents": len(seqz), "elapsedMs": zms, "domCards": uiz.get("domCards"), "litePresent": uiz.get("litePresent"), "litePainted": uiz.get("litePainted"), "litePointerEvents": uiz.get("litePointerEvents"), "sameIds": sorted(c["id"] for c in stz["cards"]) == sorted(c["id"] for c in st_ready["cards"])}
    assert vz and vz["scale"] <= 0.40, "W2 zoom-out did not reach lite range"
    # view all via real visible button; legacy has data-im=view-all, toolbar may use board-more menu.
    pt = visible_button_point(page, ['[data-im="view-all"]', '[data-im="board-more-view-all"]'], "查看全部")
    if not pt:
        more = visible_button_point(page, ['[data-im="board-more"]', '[data-im="board-more-menu"]', '[aria-label="更多"]'])
        if more:
            mouse_click(page, more, wait=150); pt = visible_button_point(page, ['[data-im="board-more-view-all"]', '[data-im="view-all"]'], "查看全部")
    require_ok = True
    if not pt:
        steps["viewAll"] = {"controlFound": False, "pageTextSample": uiz.get("bodyText", "")[:160]}; res["errors"].append({"stage": "viewAll", "error": "view-all control not visible in desktop toolbar; not forced via store"})
        require_ok = False
    else:
        t_va = time.monotonic(); mouse_click(page, pt, wait=200)
        # wait scale to change bounded rAF via polling actual transform
        def changed():
            u = read_ui(page); v = view_of(u)
            return {"ui": u, "view": v} if v and (abs(v["x"] - vz["x"]) > 1 or abs(v["y"] - vz["y"]) > 1 or abs(v["scale"] - vz["scale"]) > 0.02) else None
        va = None
        for _ in range(40):
            va = changed()
            if va: break
            page.wait_for_timeout(120)
        page.wait_for_timeout(250); uiva = read_ui(page); vva = view_of(uiva); stva = json_state(sess, bid)
        # expected visible from raw dataset + actual viewport and view (independent arithmetic, no production render plan import)
        exp = 0; vp = uiva.get("viewport") or {}
        if vva:
            left = -vva["x"] / vva["scale"]; top = -vva["y"] / vva["scale"]; ww = vp["w"] / vva["scale"]; wh = vp["h"] / vva["scale"]
            exp = sum(1 for c in stva["cards"] if c["x"] < left + ww and c["x"] + c["w"] > left and c["y"] < top + wh and c["y"] + c["h"] > top)
        steps["viewAll"] = {"controlFound": True, "control": pt, "beforeView": vz, "afterView": vva, "elapsedMs": round((time.monotonic() - t_va) * 1000.0, 1), "expectedVisibleFromRaw": exp, "domCardsAfter": uiva.get("domCards"), "liteAfter": uiva.get("litePainted"), "litePointerEvents": uiva.get("litePointerEvents"), "viewChanged": bool(vva and vz and (abs(vva["x"] - vz["x"]) > 1 or abs(vva["y"] - vz["y"]) > 1 or abs(vva["scale"] - vz["scale"]) > 0.02)), "sameIds": sorted(c["id"] for c in stva["cards"]) == sorted(c["id"] for c in st_ready["cards"]), "noNewCards": len(stva["cards"]) == 500}
        assert steps["viewAll"]["viewChanged"] and exp > 0, "W2 View All did not change view to show legal cards"
        res["screenshots"].append(screenshot(sess, out / "w2-500-mixed-viewall.png"))
        # low-zoom select real lite card; store selection is cross-checked
        lt = find_lite_target(page, stva, uiva, prefer_id="f00005")
        steps["liteSelect"] = {"target": {k: lt.get(k) for k in ("id", "clientX", "clientY", "scale", "hit")} if lt else None}
        if lt:
            mouse_click(page, {"x": lt["clientX"], "y": lt["clientY"]}, wait=300)
            ui_sel = read_ui(page); st_sel = json_state(sess, bid); ssel = store_selection(page)
            if not (ssel or []): page.wait_for_timeout(240); ui_sel = read_ui(page); ssel = store_selection(page)
            per = st_sel.get("selection") or []
            ok_sel = lt["id"] in (ssel or per or [c["id"] for c in ui_sel.get("fullCards", []) if c.get("selected")])
            steps["liteSelect"].update({"piniaStoreSelection": ssel, "uiSelectedIds": ui_sel.get("selected"), "persistedSelection": per, "fullCardsAfter": [(c["id"], c.get("state"), c.get("selected")) for c in ui_sel.get("fullCards", [])], "liteAfter": ui_sel.get("litePainted"), "verified": bool(ok_sel), "cardCount": len(st_sel.get("cards", []))})
            assert ok_sel, "W2 lite-card selection not verified"
        # Low-zoom drag on a DIFFERENT unselected lite card (the selected card is promoted to full DOM and its tiny
        # resize handles cover the center; dragging it would resize, not move). f00015 is rightmost col row2, moving
        # right 4 CSS px lands in empty space with no neighbor/group collision.
        steps["liteDrag"] = {"attempted": False}
        # Real blank click clears selection, returning f00005 to the lite layer; then drag it right 4px (safe empty right column).
        bp_clear = blank_point_right(page)
        if bp_clear: mouse_click(page, bp_clear, wait=260)
        ui_after_sel = read_ui(page); st_after_sel = json_state(sess, bid)
        steps["liteDrag"]["deselect"] = {"clickedBlank": bool(bp_clear), "selectionAfter": st_after_sel.get("selection") or [], "storeSelectionAfter": store_selection(page), "domCardsAfter": [c["id"] for c in ui_after_sel.get("fullCards", [])], "liteAfter": ui_after_sel.get("litePainted")}
        lt2 = find_lite_target(page, st_after_sel, ui_after_sel, prefer_id="f00005")
        steps["liteDrag"]["target"] = {k: lt2.get(k) for k in ("id", "clientX", "clientY", "scale", "hit")} if lt2 else None
        if lt2:
            view_lt = view_of(ui_after_sel); state_before_drag = st_after_sel
            ddx, ddy = 4.0, 0.0
            page.mouse.move(lt2["clientX"], lt2["clientY"]); page.wait_for_timeout(30); page.mouse.down(); page.wait_for_timeout(20)
            for i in range(1, 6): page.mouse.move(lt2["clientX"] + ddx * i / 5.0, lt2["clientY"] + ddy * i / 5.0); page.wait_for_timeout(18)
            page.mouse.up(); page.wait_for_timeout(250)
            drag0 = {"ok": True, "mode": "lite", "cardId": lt2["id"], "clientDelta": [ddx, ddy], "start": {"x": lt2["clientX"], "y": lt2["clientY"]}, "steps": 5}
            wd = poll_backend_until(sess, bid, lambda s: (lambda c: c is not None and (abs(c["x"] - (card_by_id(state_before_drag, lt2["id"]) or {}).get("x", c["x"])) > 0.5 or abs(c["y"] - (card_by_id(state_before_drag, lt2["id"]) or {}).get("y", c["y"])) > 0.5))(card_by_id(s, lt2["id"])), timeout_s=6.0, pump_ms=180)
            after_card = card_by_id(wd.get("state") or json_state(sess, bid), lt2["id"]); before_card = card_by_id(state_before_drag, lt2["id"])
            steps["liteDrag"].update({"attempted": True, "targetCardId": lt2["id"], "targetMode": "lite", "result": drag0, "scale": view_lt["scale"], "beforePosition": position(before_card), "afterPosition": position(after_card), "expectedDelta": [ddx / view_lt["scale"], ddy / view_lt["scale"]], "actualDelta": {"dx": after_card["x"] - before_card["x"], "dy": after_card["y"] - before_card["y"]} if after_card and before_card else None, "viewBefore": view_lt, "viewAfter": view_of(read_ui(page)), "saved": bool(wd.get("reached")), "saveWaitMs": wd.get("waitedMs")})
            if not wd.get("reached") or abs((after_card["x"] - before_card["x"]) - ddx / view_lt["scale"]) > 3.5: res["errors"].append({"stage": "liteDrag", "error": "low-zoom drag was not verified or not saved", "detail": {k: steps["liteDrag"].get(k) for k in ("beforePosition", "afterPosition", "expectedDelta", "actualDelta", "saved")}})
        res["screenshots"].append(screenshot(sess, out / "w2-500-mixed-low.png")) if len(res["screenshots"]) < SCREENSHOT_BUDGET else None
    # restore to normal via real wheel and enter full interaction layer by explicit production wheel; then edit/save actual DOM card.
    # Restore zoom around the blank gap between f00001 and f00002 (not a card body, whose own scroll can consume wheel).
    ui_anchor = read_ui(page); st_anchor = json_state(sess, bid); v_anchor = view_of(ui_anchor); vp_anchor = ui_anchor["viewport"]
    gap_world = {"x": 80.0 + 240.0 + 12.0, "y": 100.0 + 75.0}
    bp2 = {"x": vp_anchor["left"] + v_anchor["x"] + gap_world["x"] * v_anchor["scale"], "y": vp_anchor["top"] + v_anchor["y"] + gap_world["y"] * v_anchor["scale"]}
    seq2 = wheel_until(page, bp2, -150.0, lambda v, d: bool(v and v["scale"] >= 0.90), max_steps=20)
    ui_normal = read_ui(page); v_normal = view_of(ui_normal); st_after_va = json_state(sess, bid)
    steps["restoreZoom"] = {"toView": v_normal, "wheelEvents": len(seq2), "domCards": ui_normal.get("domCards"), "lite": ui_normal.get("litePainted"), "cardCount": len(st_after_va.get("cards", [])), "sameIds": sorted(c["id"] for c in st_after_va["cards"]) == sorted(c["id"] for c in st_ready["cards"])}
    assert v_normal and v_normal["scale"] >= 0.9, "W2 restore normal zoom failed"
    # edit save using actual text|reply visible at normal zoom
    suffix = " [W2桌面保存核对]"
    ed, st_after_edit = edit_visible_card(sess, bid, st_after_va, ui_normal, suffix); steps["editSave"] = ed
    assert ed.get("contentPersisted") and ed.get("savedReached"), "W2 edit/save failed"
    # switch to conversation and reenter via visible UI
    conv_pt = click_button(page, ['[data-target-mode="conversation"]'], "对话")
    page.wait_for_function("() => !document.querySelector('.board-surface')", timeout=15000); page.wait_for_timeout(350)
    ui_conv = read_ui(page); st_conv = json_state(sess, bid)
    steps["conversation"] = {"button": conv_pt, "boardVisible": ui_conv.get("boardVisible"), "href": ui_conv.get("href"), "boardStateContentPersists": suffix in str((card_by_id(st_conv, ed["target"]["cardId"]) or {}).get("content", "")), "pageErrors": list(sess.page_errors)[:12]}
    assert not ui_conv.get("boardVisible"), "W2 conversation mode did not unmount board"
    tp2 = click_button(page, ['[data-target-mode="interactive"]'], "互动模式")
    page.wait_for_function("() => !!document.querySelector('.board-surface')", timeout=30000); page.wait_for_timeout(650)
    ui_re = read_ui(page); st_re = json_state(sess, bid); re_card = card_by_id(st_re, ed["target"]["cardId"])
    steps["reenterBoard"] = {"button": tp2, "view": view_of(ui_re), "domCards": ui_re.get("domCards"), "contentAfterReenter": suffix in str((re_card or {}).get("content", "")), "cardCount": len(st_re.get("cards", [])), "sameIds": sorted(c["id"] for c in st_re["cards"]) == sorted(c["id"] for c in st0["cards"]), "otherCardsUnchanged": all((card_by_id(st_re, c["id"]) or {}).get("content") == c.get("content") for c in st_after_edit["cards"] if c["id"] != ed["target"]["cardId"]), "pageErrors": list(sess.page_errors)[:20]}
    assert re_card is not None and steps["reenterBoard"]["contentAfterReenter"] and len(st_re["cards"]) == 500, "W2 content/count wrong after reenter"
    assert not sess.page_errors, "W2 page errors: %rr" % (sess.page_errors[:5],)
    res["resources"].append(resource_snapshot(sess, out, "W2-after-reenter"))
    res["screenshots"].append(screenshot(sess, out / "w2-after-reenter.png"))
    res["summary"] = {"initialStateCards": len(st0["cards"]), "initialDomCards": ui_ready.get("domCards"), "mixedStateKinds": kinds, "imageCoversVisible": images.get("coverImages"), "imageCoversComplete": images.get("coversComplete"), "panViewDelta": [steps["pan"].get("movedX"), steps["pan"].get("movedY")], "zoomReachedScale": vz.get("scale") if vz else None, "viewAllAfterScale": vva.get("scale") if vva else None, "viewAllExpectedVisible": steps.get("viewAll", {}).get("expectedVisibleFromRaw"), "viewAllElapsedMs": steps.get("viewAll", {}).get("elapsedMs"), "liteSelected": steps.get("liteSelect", {}).get("verified"), "liteDragSaved": steps.get("liteDrag", {}).get("saved"), "editPersisted": ed.get("savedReached"), "editAfterReenter": steps["reenterBoard"]["contentAfterReenter"], "cardCount500": len(st_re["cards"]) == 500, "pageErrorCount": len(sess.page_errors)}
    res["ok"] = bool(steps["viewAll"].get("viewChanged") and steps.get("liteSelect", {}).get("verified") and ed.get("savedReached") and steps["reenterBoard"]["contentAfterReenter"] and len(st_re["cards"]) == 500 and not sess.page_errors and not ed.get("wrongNewCards") and not steps.get("liteDrag", {}).get("failureVerified", False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--native", default=str(DEFAULT_NATIVE))
    ap.add_argument("--model-cache-dir", default=str(DEFAULT_MODEL))
    ap.add_argument("--scenarios", default="W1,W2")
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--w1-only", action="store_true")
    a = ap.parse_args()
    out = Path(a.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    R.EVIDENCE = out / "run-evidence"; (R.EVIDENCE / "runtime").mkdir(parents=True, exist_ok=True); (R.EVIDENCE / "fixtures").mkdir(parents=True, exist_ok=True)
    resources0 = resources_brief(); others0 = other_qio_processes()
    summary = {"startedAt": now_iso(), "kind": "phase3b-final-windows-tauri-release-webview2", "isTauriRelease": True, "notChromium": True, "scenarios": list(x for x in a.scenarios.split(",") if x), "beforeResources": resources0, "beforeOtherQio": others0, "otherQioDetected": bool(others0), "singleInstancePolicy": "read-only detect other QIO release/backend processes; refuse launch; never stop a user instance", "scenarioResults": {}}
    if a.self_check:
        r = prepare_runtime(a.native, out, a.model_cache_dir)
        summary["selfCheck"] = {"prepared": r, "otherQio": others0, "singleInstanceSafe": not bool(others0), "resources": resources_brief()}
        write_json(out / "desktop-self-check.json", summary); print("SELFCHECK_OK", r["isolatedAppDir"], "otherQio", others0, flush=True); return
    if others0:
        summary["result"] = "RESOURCE_BLOCKED"; summary["reason"] = "another QIO instance is running; refusing to start/close user app"; write_json(out / "desktop-summary.json", summary); print("RESOURCE_BLOCKED other QIO", others0, flush=True); return
    prep = prepare_runtime(a.native, out, a.model_cache_dir); summary["runtime"] = prep; summary["exe"] = {"path": prep["exe"], "sha256": prep["sha256"]}; summary["sidecar"] = {"sha256": prep["sidecarSha256"]}
    srv = None; fatal = None
    try:
        srv = R.start_fake_provider()
        for sc in summary["scenarios"]:
            if sc not in ("W1", "W2"): raise ValueError("unknown desktop scenario " + sc)
            others = other_qio_processes()
            if others:
                summary["scenarioResults"][sc] = {"result": "RESOURCE_BLOCKED", "otherQio": others}; continue
            ident = {"_exe": prep["exe"], "exeSha256": prep["sha256"], "isTauriRelease": True, "sourceCommit": T_PROD_SHA, "nativeBuildSource": prep["sourceNative"], "modelCacheSource": prep["modelCacheSource"]}
            rr = run_desktop_scenario(sc, a, out, ident, srv); summary["scenarioResults"][sc] = rr
            summary["after" + sc] = {"completedAt": now_iso(), "resources": resources_brief(), "otherQio": other_qio_processes(), "cleanup": rr.get("exitCleanup")}
            write_json(out / "desktop-summary.json", summary)
            if sc == "W1" and a.w1_only: break
        rows = summary["scenarioResults"]
        all_ok = bool(rows) and all(r.get("ok") is True for r in rows.values()); summary["ok"] = all_ok; summary["result"] = "PASS" if all_ok else "FAIL_OR_PARTIAL"
        summary["scope"] = "Windows Tauri Release exe (verified SHA) + WebView2 + isolated data + real Python backend sidecar + local synthetic fake provider. Not headless Chromium. This round no same-machine historical B desktop control (native-B lacks final source identity); browser B/T separately performed."
        summary["finishedAt"] = now_iso(); write_json(out / "desktop-summary.json", summary)
        print("DESKTOP_DONE", summary["result"], {k: {"ok": r.get("ok"), "summary": r.get("summary"), "errors": r.get("errors", [])[:1]} for k, r in rows.items()}, flush=True)
    except Exception as ex:
        summary["ok"] = False; summary["result"] = "FAIL_OR_PARTIAL"; summary["fatal"] = str(ex)[:900]; summary["traceback"] = traceback.format_exc()[-3500:]; write_json(out / "desktop-summary.json", summary); raise
    finally:
        try:
            if srv: srv.shutdown()
        except Exception: pass
        summary["finishedAt"] = now_iso(); summary["finalResources"] = resources_brief(); summary["finalOtherQio"] = other_qio_processes()
        try: write_json(out / "desktop-summary.json", summary)
        except Exception: pass


if __name__ == "__main__":
    main()
