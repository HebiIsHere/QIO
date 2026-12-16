# -*- coding: utf-8 -*-
"""Agent F isolated loopback smoke for baseline B: prove fresh production dist + real backend + real browser loads.
No formal timing here. Scratch outputs in ignored evidence runtime; final summary separately committed.
"""
import os, sys, json, time, argparse, hashlib, shutil, subprocess, datetime
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import phase3b_f_runtime as R
import phase3b_f_browser as B
import phase3b_f_core as CORE
import phase3b_f_fixtures as FX
from playwright.sync_api import sync_playwright

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--out",type=Path,required=True); ap.add_argument("--dist",type=Path,required=True); ap.add_argument("--backend-src",type=Path,required=True); ap.add_argument("--expected-exe-sha256",default="7479be5cd8669da4fc45924c4570242db03ef5b56b1f44e904b49cca845f12b"); ap.add_argument("--clear-runtime",action="store_true"); a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    runtime=R.EVIDENCE/"runtime"; runtime.mkdir(parents=True,exist_ok=True)
    exe=R.DESKTOP_DIR/"qio-B.exe"
    ver=CORE.verify_artifact(exe,a.expected_exe_sha256)
    manifest_external=Path("D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-B.manifest.json")
    tm=CORE.tree_manifest(a.dist)
    supplied_manifest=json.loads(manifest_external.read_text(encoding="utf-8")) if manifest_external.exists() else None
    meta={"kind":"isolated-browser-smoke","at":R.now_iso(),"python":sys.version,"dist":str(a.dist.resolve()),"distTree":{k:tm[k] for k in ("count","bytes","sha256")},"savedManifest":{k:supplied_manifest[k] for k in ("count","bytes","sha256")} if supplied_manifest else None,"exe":ver,"backendSrc":str(a.backend_src.resolve()),"isTauriRelease":False,"turbo_mode":False}
    data=runtime/"smoke-backend-data"
    if a.clear_runtime and data.exists() and data.resolve().is_relative_to(runtime.resolve()): shutil.rmtree(data)
    be=R.Backend(data_dir=data,port=8734); srv=R.start_fake_provider(); static=R.StaticServer(a.dist); pw=None; bp=None
    try:
        be.start(a.backend_src); print("backend up",be.port,flush=True)
        be.seed_fake(srv.server_port); meta["health"]=be.health; meta["backend"]={"port":be.port,"dataDir":str(be.data),"pid":be.proc.pid,"source":str(a.backend_src.resolve()),"fakeProviderOnly":True}
        boards=be.req("/api/interactive/boards"); meta["boards"]=boards
        api_failures=0
        print("boards answer keys",list(boards),flush=True)
        ds=FX.make_fixedvisible(100)
        # Prefer default board created by backend. If none, create explicit smoke board (not real user DB).
        arr=boards.get("boards",[]); bid=(next((b.get("id") for b in arr if b.get("id")=="board_default"),None) or (arr[0].get("id") if arr else None) or "board_default")
        try:
            meta["seeded"]=be.reset_board(ds,bid)
            print("seeded",meta["seeded"]["digest"]["counts"],flush=True)
        except Exception as ex: meta["seedError"]=str(ex)[:500]; print("SEED ERR",ex,flush=True); raise
        pw=sync_playwright().start()
        bp=B.ServedProduction(pw,a.dist,static.url,be.token)
        print("browser version",bp.browser.version,flush=True)
        try:
            st=B.wait_board(bp.page,30000); print("first board loaded",st,flush=True)
            import re
            def topic_state():
                log=json.loads(bp.js()); paths=[x.get("path","") for x in log.get("requests",[]) if x.get("path","").endswith("/state") and x.get("kind")=="response"]; ids=[m.group(1) for pth in paths for m in [re.match(r"/api/interactive/boards/([^/]+)/state",pth)] if m]; return next((x for x in ids if x!="board_default"),None)
            bid=B.wait_until(topic_state,timeout=10000) or bid; meta["activeBoardId"]=bid; meta["boardsAfterLoad"]=be.req("/api/interactive/boards")
            meta["seeded"]=be.reset_board(ds,bid)
            for key_bid in (bid,"board_default"):
                bp.page.add_init_script("try { if (location.origin === 'http://127.0.0.1:5199') { localStorage.setItem('qio-board-view:' + %s, %s); localStorage.setItem('qio-board-hint-seen', '1'); } } catch(e) {}" % (json.dumps(key_bid), json.dumps(json.dumps(ds["initialView"]))))
            bp.page.reload(wait_until="load",timeout=30000); st=B.wait_board(bp.page,30000); B.wait_until(lambda: topic_state()==bid,timeout=10000); bp.page.wait_for_timeout(300); st=B.wait_board(bp.page,30000); meta["initialDom"]=st; print("board loaded",st,flush=True)
        except Exception as ex:
            meta["loadError"]=str(ex)[:700]; meta["pageErrors"]=bp.page_errors; meta["console"]=bp.console[-40:]; meta["failed"]=bp.failed[-30:]; meta["externalRequests"]=bp.external; meta["page"]=bp.js(); meta["requests"]=bp.requests[-80:]; meta["backendState"]=be.req("/api/interactive/boards/board_default/state"); meta["screenshot"]=bp.screenshot(a.out/"failed-load.png"); (a.out/"smoke-debug.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding="utf-8"); print("LOADERROR",json.dumps({k:meta.get(k) for k in ("pageErrors","console","failed","externalRequests","requests")},ensure_ascii=False)[:5000],flush=True); raise
        bp.page.wait_for_timeout(1500)
        snap=bp.snapshot(); meta["snapshot"]=snap
        px=bp.canvas_sample(); meta["canvasSample"]=px
        shot=bp.screenshot(a.out/"smoke-b-board.png"); meta["screenshot"]=shot
        meta["pageErrors"]=bp.page_errors; meta["console"]=bp.console[-20:]; meta["failed"]=bp.failed[-20:]; meta["externalRequests"]=bp.external; meta["requestsCount"]=len(bp.requests)
        meta["page"]=bp.js(); meta["metrics"]=bp.metrics(); meta["heap"]=bp.heap(); meta["domCounters"]=bp.dom()
        meta["ok"]=bool(snap.get("ok") and snap.get("entry",{}).get("title")=="QIO" and len(snap.get("fullCards",[]))==100 and not bp.page_errors and not bp.external and not [f for f in bp.failed if "ERR_ABORTED" not in f.get("error","")])
        (a.out/"smoke-b-board.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps({"ok":meta["ok"],"cards":len(snap.get("fullCards",[])),"dialogs":snap.get("dialogs"),"screenshot":shot,"pageErrors":bp.page_errors,"failed":bp.failed,"external":bp.external,"requests":len(bp.requests),"title":snap.get("entry",{}).get("title"),"health":be.health},ensure_ascii=False),flush=True)
    finally:
        try:
            if bp: bp.close()
            if pw: pw.stop()
            static.stop(); srv.shutdown(); be.stop()
        except Exception as ex: print("cleanup",ex,flush=True)

if __name__=="__main__": main();