"""Agent E real Windows Tauri Release + WebView2 acceptance runner (isolated dirs, fake provider only).
Reuses Agent F TauriSession launcher read-only; independent expected/classification from phase3b_e_visual.
"""
from __future__ import annotations
import argparse, hashlib, json, os, re, sys, time, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent
FSCRIPTS=Path(os.environ.get("QIO_F_SCRIPTS_DIR", str(HERE)))
sys.path.insert(0,str(HERE)); sys.path.insert(0,str(FSCRIPTS))
import phase3b_e_visual as V
import phase3b_f_desktop as FD
import phase3b_f_runtime as R

def sha256(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--exe",required=True)
    ap.add_argument("--expected-sha256",required=True)
    ap.add_argument("--out",required=True,type=Path)
    ap.add_argument("--data-dir",required=True,type=Path)
    ap.add_argument("--webview-dir",required=True,type=Path)
    ap.add_argument("--scenarios",default="grid,grid@0.25,grid@viewall")
    a=ap.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
    actual=sha256(a.exe)
    if actual.lower()!=a.expected_sha256.lower(): raise SystemExit("exe SHA mismatch: "+actual)
    result={"meta":{"startedAt":time.strftime("%Y-%m-%dT%H:%M:%S"),"evidenceLevel":"windows-tauri-release-webview2-cdp","exe":str(Path(a.exe).resolve()),"exeSha256":actual,"scenarios":a.scenarios},"runs":[],"errors":[]}
    srv=R.start_fake_provider(); sess=None
    try:
        sess=FD.TauriSession(a.exe,a.data_dir,a.webview_dir); sess.start(); sess.api=sess.backend_info(); result["meta"]["health"]=sess.wait_ready(60); result["meta"]["onboarding"]=sess.seed_fake(srv.server_port)
        sess.page.reload(wait_until="load",timeout=30000); sess.page.wait_for_function("()=>document.body.innerText.length>0",timeout=30000); sess.page.wait_for_timeout(500)
        close_pt=sess.page.evaluate("()=>{const e=document.querySelector('[role=\"dialog\"][aria-label=\"首次引导\"] .onboarding-close'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
        if close_pt: sess.page.mouse.click(close_pt["x"],close_pt["y"]); sess.page.wait_for_timeout(400)
        pt=sess.page.evaluate("()=>{const e=document.querySelector('[data-target-mode=\"interactive\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
        if not pt: raise RuntimeError("interactive mode switch not found")
        sess.page.mouse.click(pt["x"],pt["y"]); sess.page.wait_for_function("()=>!!document.querySelector('.board-surface')",timeout=30000); sess.page.wait_for_timeout(900)
        entries=sess.page.evaluate("()=>performance.getEntriesByType('resource').map(e=>e.name).filter(n=>n.includes('/api/interactive/boards/')&&n.endsWith('/state'))")
        ids=[m.group(1) for u in entries for m in [re.search(r"/api/interactive/boards/([^/]+)/state",u)] if m]; bid=next((x for x in ids if x!="board_default"),"board_default"); result["meta"]["activeBoardId"]=bid
        sess.page.add_init_script(V.CANVAS_OBSERVE_JS)
        for sc in a.scenarios.split(","):
            sc=sc.strip(); base_sc=sc.split("@")[0]; vs=1.0; do_viewall=False
            if "@" in sc:
                tail=sc.split("@",1)[1]
                if tail=="viewall": do_viewall=True
                else: vs=float(tail)
            raw=V.fixture_basic(include_huge=False) if base_sc=="grid" else V.fixture_mixed()
            raw["boardId"]=bid
            cur=sess.req("/api/interactive/boards/%s/state"%bid); seq=int(cur.get("seq") or 0); raw["seq"]=seq
            sess.req("/api/interactive/boards/%s/state"%bid,{"state":raw,"reason":"phase不老 phase3b-e-webview二郎神view2-acceptance"},method="PUT")
            sess.page.evaluate("(a)=>{for(const k of a.keys)localStorage.setItem('qio-board-view:'+k,JSON.stringify(a.view));localStorage.setItem('qio-board-hint-seen','1');}",{"keys":[bid,"board_default"],"view":{"x":0,"y":0,"scale":vs}})
            sess.page_errors.clear()
            sess.page.reload(wait_until="load",timeout=30000); sess.page.wait_for_function("()=>!!document.querySelector('.board-surface')",timeout=30000); sess.page.wait_for_timeout(1200)
            viewall_check=None
            if do_viewall:
                try:
                    # R6：真实鼠标点击 + rAF 稳定 + 独立 View All 结果校验（view 变化且合法对象入视野）。
                    btn_pt=sess.page.evaluate("()=>{const e=document.querySelector('[data-im=\"view-all\"]'); if(!e)return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};}")
                    if btn_pt:
                        dom_before=sess.page.evaluate(V.READ_JS); view_before=V.parse_surface_view(dom_before,(0,0,vs))
                        sess.page.mouse.move(btn_pt["x"],btn_pt["y"]); sess.page.mouse.click(btn_pt["x"],btn_pt["y"])
                        sess.page.wait_for_function("()=>{const s=document.querySelector('.board-surface'); if(!s)return false; window.__p3beVA=(window.__p3beVA||{last:null,same:0}); const t=getComputedStyle(s).transform; if(t==='none'||t===window.__p3beVA.last){window.__p3beVA.same++;}else{window.__p3beVA.same=0;window.__p3beVA.last=t;} return window.__p3beVA.same>=2;}",timeout=5000,polling="raf")
                        dom_va=sess.page.evaluate(V.READ_JS); view_after=V.parse_surface_view(dom_va,(0,0,vs)); vp_r=dom_va.get("vp") or {"w":dom_va["inner"][0],"h":dom_va["inner"][1]}
                        viewall_check=V.verify_viewall_result(raw["cards"],view_before,view_after,(vp_r["w"],vp_r["h"]))
                        if not viewall_check["ok"]: result["errors"].append("viewall-verify:"+str(viewall_check["reasons"])[:180])
                    else: result["errors"].append("viewall-button-missing")
                except Exception as ex: result["errors"].append("viewall:"+str(ex)[:200])
            shot=a.out/(base_sc+("@"+sc.split("@",1)[1] if "@" in sc else "")+"-webview2.png")
            sess.page.screenshot(path=str(shot),full_page=False)
            dom=sess.page.evaluate(V.READ_JS)
            recs=sess.page.evaluate("() => { const x=window.__p3beCanvas; return x ? x.records.splice(0,x.records.length) : []; }")
            actual_view=V.parse_surface_view(dom,(0,0,vs))
            dpr=float(dom.get("dpr",1) or 1)
            attribution=V.attribute_canvas_cards(recs,raw["cards"],float(actual_view[2])*dpr,float(actual_view[0])*dpr,float(actual_view[1])*dpr)
            snap={"dom":dom,"state":raw,"input":{"view":{"x":actual_view[0],"y":actual_view[1],"scale":actual_view[2]},"size":dom["inner"]},"canvasAttribution":attribution,"canvasOpTally":V.tally(recs),"canvasRecordsSample":[r for r in recs if r.get("op") in ("fillText","fillRect","drawImage","strokeText")],"canvasFillTextsSample":[(r.get("args") or [""])[0] for r in recs if r.get("op")=="fillText"][:80]}
            expected=V.expected_for_snapshot(snap,raw,actual_view,dom["inner"])
            cls=V.classify(snap,expected,actual_view,dom["inner"])
            after=sess.req("/api/interactive/boards/%s/state"%bid).get("state",{})
            loss=V.data_loss_check(raw,after,[])
            row={"scenario":sc,"screenshot":str(shot),"classification":cls,"expected":V.expected_state_brief(expected),"dataLoss":loss,"viewAllCheck":viewall_check,"dom":dom,"canvasOpTally":snap["canvasOpTally"],"canvasRecordsSample":snap["canvasRecordsSample"],"canvasFillTextsSample":snap["canvasFillTextsSample"],"errors":list(sess.page_errors)}
            result["runs"].append(row); V.save_result(a.out,result)
            print(sc,"cards",cls["fullMountedCards"],"expVis",cls["expectedVisibleCards"],"actual",cls["actualVisibleCards"],"lite",cls["lightweightPaintedCards"],"miss",cls["missingVisibleCards"][:4],"dup",cls["duplicateVisibleCards"],"loss",loss["dataLoss"],"errs",len(sess.page_errors),flush=True)
    except Exception as ex:
        result["errors"].append(traceback.format_exc()); V.save_result(a.out,result); raise
    finally:
        try:
            if sess: sess.stop()
            srv.shutdown()
        except Exception: pass
    print(json.dumps({"runs":len(result["runs"]),"errors":len(result["errors"]),"out":str(a.out)},ensure_ascii=False))

if __name__=="__main__": main()
