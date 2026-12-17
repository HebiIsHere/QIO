# -*- coding: utf-8 -*-
"""Agent D R6 small real-browser smoke for phase3b_f_measure/contract helpers (not a formal perf run).
Uses isolated real backend + fake loopback provider + production S build; no high-load matrix."""
import sys, json, time, traceback, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import phase3b_f_runtime as R, phase3b_f_browser as B, phase3b_f_contract as K, phase3b_f_measure as M, phase3b_f_fixtures as FX, phase3b_f_formal as F
from playwright.sync_api import sync_playwright

def main():
    import os
    dist = Path(sys.argv[1]) if len(sys.argv)>1 else Path(r'D:/qio-dev/QIO_Phase3B_Closeout/build/S')
    out = Path(sys.argv[2]) if len(sys.argv)>2 else Path(r'D:/qio-dev/QIO_Phase3B_Closeout/raw/agent-d/r6-smoke')
    out.mkdir(parents=True, exist_ok=True); runtime=R.EVIDENCE/'runtime'; data=runtime/'agent-d-smoke-backend-data'
    # Exclusive agent D backend port (8738 default; env override); ephemeral static port; never shared 8734.
    port=int(os.environ.get('QIO_R6_BACKEND_PORT', os.environ.get('QIO_F_BACKEND_PORT', '8738')))
    static=R.StaticServer(dist, int(os.environ.get('QIO_R6_STATIC_PORT', '0')) or 0)
    be=R.Backend(data_dir=data, port=port, allowed_origins='http://127.0.0.1:%d,http://127.0.0.1:5199' % static.srv.server_port); srv=R.start_fake_provider(); pw=None; bp=None; result={'kind':'agent-d-r6-real-browser-smoke','dist':str(dist),'backendPort':port,'staticPort':static.srv.server_port,'steps':{}}
    try:
        be.start(Path(r'D:/qio-dev/worktrees/p3b-closeout-d/backend/src')); be.seed_fake(srv.server_port)
        pw=sync_playwright().start()
        bid=F.prepare_active_board(be,dist,static.url,pw); result['activeBoardId']=bid
        ds=FX.make_fixedvisible(20); view={'x':0,'y':0,'scale':1}; be.reset_board(ds,bid,view)
        # 1) Mount split: real app-home page, click interactive mode with real page.mouse, rAF-stable observer.
        bp=B.ServedProduction(pw,dist,static.url,be.token,view=view,board_id=bid)
        bp.page.goto(static.url+'/#/', wait_until='load', timeout=30000)
        bp.page.wait_for_function("()=>!!document.querySelector('[data-target-mode=\"interactive\"]')", timeout=30000)
        M.prepare_probes(bp, mount=True)
        m=M.measure_enter_board(bp, image_expected=False, timeout_ms=30000)
        result['steps']['mount']=m
        # wait for real board cards (rAF polling via DOM, no fixed sleep); keep the page that just entered for correctness.
        deadline=time.time()+12
        while time.time()<deadline:
            dom=M.dom_geometry(bp)
            if len(dom.get('fullCards') or []) + (dom.get('liteCount') or 0) > 0: break
            bp.page.wait_for_timeout(100)
        # re-check after a few rAF frames: the S app may re-enter interactive route; verify cards remain.
        cards_now=len((M.dom_geometry(bp).get('fullCards') or []))
        result['steps']['domAfterEnter']={'fullCards':cards_now,'hash':bp.page.evaluate('()=>location.hash'),'mountStableAt':m.get('boundaries',{}).get('stableAtMs'),'mountFirstPaintAt':m.get('boundaries',{}).get('firstPaintAtMs')}
        # 2) Direct-route stable page for drag correctness (also proves same production dist real backend).
        bp.page.goto(static.url+'/#/interactive', wait_until='load', timeout=30000); B.wait_board(bp.page,30000); bp.page.wait_for_timeout(150)
        M.prepare_probes(bp, mount=False)
        dom=M.dom_geometry(bp); v=K.parse_surface_transform(dom.get('transform')) if dom.get('transform') else view
        result['steps']['boardReady']={'fullCards':len(dom.get('fullCards') or []),'liteCount':dom.get('liteCount'),'view':v,'viewport':dom.get('viewport')}
        fulls=dom.get('fullCards') or []
        if fulls:
            target=fulls[0]; sid=target['id']
            state_reader=lambda: be.req('/api/interactive/boards/%s/state'%bid).get('state')
            res=M.measure_drag(bp, target_id=sid, start_point={'clientX':target['x']+target['w']/2,'clientY':target['y']+target['h']/2}, target_mode='dom', view=v, expected_delta=(-60.0,-40.0), state_reader=state_reader, view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors)
            result['steps']['drag']=res
        # 3) Real pan on blank viewport area (verify canvas view moved, cards unchanged).
        pan_res=M.measure_view_action(bp, 'pan', state_reader=state_reader, view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors); result['steps']['pan']=pan_res
        # 4) Real wheel zoom (verify actual scale changed).
        zoom_res=M.measure_view_action(bp, 'zoom', raw_cards=ds['cards'], state_reader=state_reader, view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors); result['steps']['zoom']=zoom_res
        # 5) Real View All click (verify view changed + legal objects in view).
        viewall_res=M.measure_view_action(bp, 'viewAll', raw_cards=ds['cards'], state_reader=state_reader, view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors); result['steps']['viewAll']=viewall_res
        # 6) correct visible accounting after actions (raw+real view; no production pick)
        result['steps']['correctnessAfter']=M.board_correctness(bp, ds['cards'], fallback_view=v)
        # 7) Lite (Canvas) card real-mouse drag: the R6 §11.1 case that querySelector cannot locate.
        lite_view={'x':0.0,'y':0.0,'scale':0.3}
        bp.page.evaluate("([bid,view])=>{try{localStorage.setItem('qio-board-view:'+bid, JSON.stringify(view)); localStorage.setItem('qio-board-hint-seen','1');}catch(e){}}",[bid, lite_view])
        bp.page.reload(wait_until='load', timeout=30000); B.wait_board(bp.page,30000)
        M.prepare_probes(bp, mount=False)
        dl=time.time()+10; lite_n=0
        while time.time()<dl:
            dg=M.dom_geometry(bp); lite_n=dg.get('liteCount') or 0
            if lite_n>0: break
            bp.page.wait_for_timeout(100)
        dg=M.dom_geometry(bp); lv=K.parse_surface_transform(dg.get('transform')) if dg.get('transform') else lite_view
        lite_pt=None; lite_card=None
        toolbar=[('board-toolbar', r) for r in [dg.get('toolbarRect')] if r] if dg.get('toolbarRect') else None
        for c in sorted(ds['cards'], key=lambda c: (c['x'], c['y'])):
            pt=K.lite_card_client_point(c, lv, dg['viewport'], dpr=1.0, fraction=(0.5,0.5))
            if not pt.get('valid'): continue
            hit=bp.page.evaluate("(p)=>{const e=document.elementFromPoint(p.x,p.y); return e?(e.closest('[data-im=\"card\"]')?('card:'+e.closest('[data-im=\"card\"]').getAttribute('data-card-id')):(e.className||e.tagName)).toString().slice(0,80):null;}", {'x':pt['clientX'],'y':pt['clientY']})
            if hit and ('card:' in hit or 'board-viewport' in hit or 'board-surface' in hit or 'board-lite' in hit or 'canvas' in hit):
                lite_pt=pt; lite_card=c; break
        result['steps']['lite']={'liteCount':lite_n,'fullCards':len(dg.get('fullCards') or []),'view':lv,'chosen':None if not lite_card else {'id':lite_card['id'],'clientX':lite_pt['clientX'],'clientY':lite_pt['clientY'],'formula':lite_pt['formula']}}
        if lite_card:
            scale=float(lv['scale']); expected=(-60.0/scale, -40.0/scale)
            lite_drag=M.measure_drag(bp, target_id=lite_card['id'], start_point={'clientX':lite_pt['clientX'],'clientY':lite_pt['clientY']}, target_mode='lite', view=lv, expected_delta=expected, state_reader=state_reader, view_reader=lambda: M.dom_view(bp), page_errors_reader=lambda: bp.page_errors)
            result['steps']['liteDrag']=lite_drag
            result['ok']=bool(result['steps'].get('ok', True) and lite_drag.get('ok'))
        result['steps']['correctnessAfter']=result['steps'].get('correctnessAfter')
        result['note']='Smoke of R6 helpers against S production build + real isolated backend; not formal performance data and not a T acceptance result.'
    except Exception as ex:
        result['ok']=False; result['error']=str(ex)[:900]; result['trace']=traceback.format_exc()[-1800:]
    finally:
        try:
            if bp: bp.close()
            if pw: pw.stop()
            static.stop(); srv.shutdown(); be.stop()
        except Exception: pass
    (out/'smoke.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(json.dumps({'ok':result.get('ok'),'error':result.get('error'),'trace':result.get('trace','')[-800:],'steps':{k:({'ok':v.get('ok'),'split':v.get('split'),'verification':v.get('verification'),'perf':v.get('perf')} if isinstance(v,dict) and k in ('drag','pan') else (v if k=='mount' else str(v)[:500])) for k,v in result.get('steps',{}).items()}},ensure_ascii=False,default=str)[:5500])
if __name__=='__main__': main()