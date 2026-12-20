# -*- coding: utf-8 -*-
"""Separate, untimed diagnostic: real screenshot and Canvas2D drawImage destination probe.
NOT part of formal timing; opt-in observer only, no production change. One version at a time, one page.
"""
import sys, json, time, traceback, pathlib, argparse
HERE=pathlib.Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import _lead_run as R
import comparison_runtime as rt
import browser_session as bs
from playwright.sync_api import sync_playwright
def diag(role,outdir):
    out=pathlib.Path(outdir); out.mkdir(parents=True,exist_ok=True)
    fake=rt.start_fake_provider(); static=None; backend=None; br=None
    try:
        static=rt.StaticServer(pathlib.Path(R.ROLE_DIST[role]))
        backend=rt.ProbeBackend(role,src=pathlib.Path(R.ROLE_SRC[role]),python=sys.executable,data_dir=R.RUN/('data-'+role),out=out,hook_dir=None,allowed_origins='http://127.0.0.1,http://localhost,http://tauri.localhost')
        backend.start(); backend.seed(fake.server_port)
        ups=R.upload_all(backend,json.loads((R.FX/'fixtures-manifest.json').read_text(encoding='utf-8')),role,R.RUN/('data-'+role)); backend.attach_map=ups
        cards,visible=R.layout('S2',ups); bid=R.target_board(backend); R.write_state(backend,bid,cards,'diag')
        res={'version':role,'role':role,'untimedDiagnostic':True,'note':'Separate diagnostic after formal runs; diagnostic observer enabled only here; not used in timing.','steps':{}}
        with sync_playwright() as pw:
            br=bs.BrowserSession(pw,pathlib.Path(R.ROLE_DIST[role]),static.url,backend.token,backend.port,role,diagnostic=True)
            r=br.enter(); rr=br.wait_ready(visible,timeout_ms=30000); time.sleep(.7); wait=lambda n: br.page.evaluate('(n)=>new Promise(r=>{let i=0;const f=()=>{if(++i>=n)r();else requestAnimationFrame(f);};requestAnimationFrame(f);})',n); wait(4)
            normal=out/('normal-%s.png'%role); br.page.screenshot(path=str(normal))
            inf=br.card_infos(visible[:12]); res['steps']['normal']={'images':inf,'shot':normal.name,'draws':br.draw_images(0).get('calls')}
            # real zoom to .29
            zo=R.zoom_to(br,.29); wait(4); time.sleep(.7); lite=br.lite(); traced=br.draw_images(16384)
            litepng=out/('lite-%s.png'%role); br.page.screenshot(path=str(litepng)); res['steps']['lite']={'zoom':zo,'lite':lite,'canvasDrawTrace':traced,'shot':litepng.name}
            zo=R.zoom_to(br,1.0); wait(3); ok=br.wait_ready(visible,timeout_ms=30000); restore=out/('restored-%s.png'%role); br.page.screenshot(path=str(restore)); res['steps']['restored']={'zoom':zo,'ready':ok,'shot':restore.name}
            res['observerIssues']=br.page_errors
        rt.write_json(out/('diagnostic-%s.json'%role),res); print('diagnostic done',role,'shots',normal.name,litepng.name,restore.name,'draws',res['steps']['lite']['canvasDrawTrace'].get('calls'),flush=True)
    finally:
        try:
            if br: br.close()
        except Exception: pass
        try:
            if backend: backend.stop()
        except Exception: pass
        try:
            if static: static.stop()
        except Exception: pass
        try: fake.shutdown(); fake.server_close()
        except Exception: pass
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--role',required=True);ap.add_argument('--out',required=True); a=ap.parse_args(); diag(a.role,a.out)
