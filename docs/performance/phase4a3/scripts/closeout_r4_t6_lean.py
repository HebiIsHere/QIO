#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lean R4 earliest-operability real-input witness on the S1 closeout goodness.
Uses the existing guarded ResourceGuard admission / same real A1 dist and backend.
A short adaptive Python poll waits for first visible full card rAF (T5), then only
real Playwright browser mouse primitives attempt the operation. No synthetic events,
no state/CSS writes, no internal APIs. For selection only, one diagnostic decode check occurs after
the formal probe raw has been frozen.
"""
from __future__ import annotations
import argparse, hashlib, json, os, sys, time, traceback, tempfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import phase4a3_harness as h
import phase4a3_runner_core as C
import resource_monitor as rm
import resource_guard as rg
import phase4a3_run as R
import closeout_r4_s1_t6 as base
from playwright.sync_api import sync_playwright

# Page-side observer: read-only measurement listeners only.
OBS = base.R4_OBSERVER_JS
WAIT_T5 = """async () => {
  const O=window.__A3_OPENING, R=window.__R4_OBS;
  for (let i=0;i<30;i++) {
    const a=O.marks.find(m=>m.name==='T5' && m.source==='auto');
    if(a) return {t5:a.t, now:O.now(), phase:O.phase};
    await new Promise(resolve=>setTimeout(resolve,25));
  }
  return {t5:null, now:O.now(), phase:O.phase};
}"""
CHECK = """() => {
 const O=window.__R4_OBS, V=O.readView();
 return {view:V,wantPan:O.activeMode==='pan',firstPan:O.firstPan ? Object.assign({},O.firstPan) : null,
   inputs:O.inputEvents.slice(),selected:O.lastSelected.slice(),selectionChanges:O.selectionChanges.slice(),
   selectedNow:[...document.querySelectorAll('article[data-im="card"].selected')].map(e=>e.getAttribute('data-card-id'))};
}"""

def at_offset(origin, view, dx):
    return bool(view.get('transformParsed') and view.get('viewportPositive') and not view.get('inert')
                and view['boardId']==origin['boardId'] and view['topicId']==origin['topicId']
                and abs(view['scale']-origin['scale'])<.001
                and abs(view['tx']-origin['tx']-dx)<=1 and abs(view['ty']-origin['ty'])<=1)


def drag(send, point, dx):
    x,y=point['x'],point['y']
    send('mouseMoved',x,y,{'button':'none'})
    send('mousePressed',x,y,{'button':'left','buttons':1,'clickCount':1})
    try:
        for k in range(1,9):
            send('mouseMoved',x+dx*k/8,y,{'button':'left','buttons':1})
    finally:
        send('mouseReleased',x+dx,y,{'button':'left','buttons':0,'clickCount':1})


def lean_round(i, args, guard):
    mode = {2:'earliest-pan',3:'earliest-select'}[i]
    rd = Path(args.result_dir); out = rd/'S1'/('r%d'%i)
    doc = {"schema":"qio-phase4a3-closeout-r4-lean/v1","scenario":"S1","round":i,"purpose":mode,"version":"A1","baseline":C.A1_SHA,
           "startedAt":h.now_iso(),"valid":False,"sampleClassification":None,"invalidReasons":[],"errors":[],"started":False,
           "driver":"scripts/closeout_r4_t6_lean.py","fixture":"phase4a3_fixtures.py, see uploads-progress.json"}
    tstart=time.time(); env=mon=br=ctx=page=raw=None; errs=[]
    pre, admitted = R.admit_for_launch(guard)
    if not admitted:
        b=R.write_blocked_round(args.result_dir,'S1',i,pre); b["reason"]="resource guard admission refused before owned launch"
        h.write_json(Path(args.result_dir)/'invalid-resource-limit'/'S1'/('r%d-%s'%(i,pre.get('outcome','BLOCKED')))/'round.json',b)
        guard.finish(); return b
    out.mkdir(parents=True,exist_ok=True); h.write_json(out/'round.json',doc); h.write_json(out/'resource-guard.json',guard.report())
    try:
        env=C.ScenarioEnv('S1',args.dist,args.src,Path(args.run_dir),rd,os.environ.get('QIO_A3_BACKEND_PYTHON',sys.executable))
        doc['started']=True; env.prepare(reset=True); doc['seed']=env.seed_doc
        guard.register_process(env.be.proc.pid,'isolated-backend'); guard.register_owned_descendants('playwright-or-chrome')
        with sync_playwright() as pw:
            br,ctx,raw,errs=C.new_page(pw,env,out); guard.register_owned_descendants('browser-or-playwright-driver')
            mon=R.start_guarded_monitor(guard,env,out,browser=br,ctx=ctx,page=raw)
            # start_guarded_monitor registers close order relative to observe_launched's monitor cleanup.
            page=rg.GuardedPage(raw,guard)
            mon.start(); guard.check_during_round()
            doc['artifacts']={'dist':str(env.dist),'backendSrc':str(env.src),'browserVersion':br.version,'viewport':{'width':C.VIEWPORT[0],'height':C.VIEWPORT[1],'dpr':C.DPR,'boardViewport':[1600,900]}}
            doc['monitorPidsAtStart']={'backend':env.be.proc.pid,'ownedRegistered':R.registered_pids(guard)}
            nav=C.goto_conversation(page,env); doc['navigation']=nav; page.wait_for_timeout(400)
            page.evaluate('() => { '+OBS+' }')
            C.reset_and_configure_opening(page,env,env.layout['expectedVisibleImageAttachments'])
            cfg=page.evaluate('() => window.__A3_OPENING.config'); doc['probeConfigAtStart']=cfg
            assert cfg.get('diagnosticDecode') is False and cfg.get('stableFrames')==3 and cfg['idleMs']==300
            pt,clickWall=C.click_mode(page,C.CLICK_SEL); doc['entryClickPoint']=pt; guard.check_during_round()
            # Observe actual entry-click stamp (trusted Playwright mouse click from product entry button).
            t0w=time.monotonic(); t0=None
            while time.monotonic()-t0w<3:
                t0=page.evaluate("() => { const m=window.__A3_OPENING.marks.find(x=>x.name==='T0'&&x.source==='auto'); return m?m.t:null; }")
                if t0 is not None: break
                page.wait_for_timeout(20)
            assert t0 is not None, 'entry click T0 not recorded'
            doc['T0']=t0
            # CDP input diagnostics are real browser input (Input.dispatchMouseEvent). The
            # same guarded page is used; our only new logic chooses the point and sends
            # mousePressed/Released sooner after readiness, then observes native effects.
            # CDP is a scheduling optimization, not an app state write or synthetic shortcut.
            cdp = ctx.new_cdp_session(raw)
            def cdp_send(kind,x,y,extra=None):
                msg={'type':kind,'x':float(x),'y':float(y)}
                if extra: msg.update(extra)
                cdp.send('Input.dispatchMouseEvent',msg)
                return page.evaluate('() => performance.now()')
            if mode=='earliest-pan':
                # The zero-size world layer carries the transform. The viewport receives input.
                scope={'boardId':env.board,'topicId':env.topic}
                deadline=time.monotonic()+4.5
                while True:
                    find=page.evaluate(base.FIND_BLANK_JS,scope)
                    if find['ok'] or time.monotonic()>=deadline: break
                    page.wait_for_timeout(20)
                doc['eligiblePointLookup']=find
                assert find['ok'], 'no verified blank point for real pan'
                origin=find['view']
                assert abs(origin['tx'])<.01 and abs(origin['ty'])<.01 and abs(origin['scale']-1)<.001
                armedAt=page.evaluate("""origin => {
                    const O=window.__R4_OBS;
                    O.panOrigin=origin; O.captureInput=true; O.activeMode='pan';
                    O.inputEvents=[]; O.firstPan=O.dragDown=O.dragMove=null;
                    return O.panArmedAt=performance.now();
                }""",origin)
                point=find['point']
                doc['realInput']={'type':'CDP Input.dispatchMouseEvent','from':[point['x'],point['y']],
                                  'dx':base.DRAG_DX,'steps':8,'armedAt':armedAt}
                drag(cdp_send,point,base.DRAG_DX)
                page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done())))")
            else:
                # In-page, rAF-driven short wait for one concrete ordinary text card's
                # actual hit-testable rect. Then command arrives at native Playwright
                # mouse.click as the earliest feasible Python/CDP scheduling point.
                wait_card=r"""async (cardId) => { const O=window.__R4_OBS; const end=performance.now()+3600; let last=null;
                  while(performance.now()<end){
                    const e=document.querySelector('article[data-im="card"][data-card-id="'+CSS.escape(cardId)+'"]');
                    if(e){ let v=O.readView(); if(v.inert || !v.viewportPositive) {last='inert-or-no-viewport';} else { let r=e.getBoundingClientRect(), vr=e.closest('.board-viewport')?.getBoundingClientRect(); let overlap=Math.max(0,Math.min(r.right,vr.right)-Math.max(r.left,vr.left))*Math.max(0,Math.min(r.bottom,vr.bottom)-Math.max(r.top,vr.top));
                    let x=Math.round(r.left+r.width*.5), y=Math.round(r.top+r.height*.5); if(r.width>0&&r.height>0&&overlap>0&&x>vr.left+2&&x<vr.right-2&&y>vr.top+2&&y<vr.bottom-2){ const hit=document.elementFromPoint(x,y); if(hit&&hit.closest('article[data-im="card"]')===e&&!hit.closest('button,a,input,textarea,select,[role="button"],[contenteditable="true"],[contenteditable=""],svg,canvas')) { return {point:{x,y},observedAt:performance.now(),rect:{left:r.left,top:r.top,width:r.width,height:r.height},target:O.describe(hit),state:e.getAttribute('data-card-state')}; } } } }
                    await new Promise(r=>requestAnimationFrame(r)); }
                  return {timeout:true,last:last,now:performance.now()}; }"""
                rdy=page.evaluate(wait_card,base.TEXT_CARD)
                assert not rdy.get('timeout'), 'no fast hit-ready text card'
                x,y=rdy['point']['x'],rdy['point']['y']
                armedAt=page.evaluate("() => { const O=window.__R4_OBS; O.captureInput=true;O.activeMode='select';O.expectedBoard="+json.dumps(env.board)+";O.panArmedAt=performance.now();O.inputEvents=[]; return O.panArmedAt; }")
                # A single actual CDP browser press/release produces trusted pointerdown,
                # mousedown, pointerup, mouseup, click. No script-created DOM events.
                cdp_send('mousePressed',x,y,{'button':'left','clickCount':1})
                cdp_send('mouseReleased',x,y,{'button':'left','clickCount':1})
                doc['realInput']={'type':'CDP Input.dispatchMouseEvent mousePressed/mouseReleased','point':[x,y],'cardId':base.TEXT_CARD,'actualBrowserAPIs':['context.new_cdp_session(raw)','Input.dispatchMouseEvent'],'armedAt':armedAt,'hitReady':rdy}
            # Let the actual native event delivery and selection DOM mutation become visible, then sample in browser clock.
            page.wait_for_timeout(12); guard.check_during_round()
            obs=page.evaluate(CHECK); guard.check_during_round()
            doc['afterInput']=obs
            # Wait for formal corrected passive probe to settle / T9 (no decode for formal). Does not stop if T6 already succeeded.
            tphase=time.monotonic(); phase=page.phase if False else None
            while time.monotonic()-tphase<25:
                phase=page.evaluate('() => window.__A3_OPENING.phase')
                if phase in ('settled','timeout','stopped'):
                    marks=page.evaluate('() => window.__A3_OPENING.marks.filter(m=>m.source=== "auto").map(m=>m.name)')
                    if 'T9' in marks or 'T8' in marks: break
                page.wait_for_timeout(120)
            guard.check_during_round(); page.wait_for_timeout(80)
            export=page.evaluate('() => window.__A3_OPENING.export()'); snap=json.loads(export); doc['phase']=phase
            h.write_json(out/'opening.json',snap); doc['rawSnapshotSha256']=hashlib.sha256(export.encode('utf-8')).hexdigest()
            marks={m['name']:m for m in snap['marks'] if m['source']=='auto'}; rel={k:round(v['t']-t0,3) for k,v in marks.items()}
            doc['relativeMs']=rel; reqs=snap['requests']; t2=marks['T2']; req=next(r for r in reqs if r['id']==t2['detail']['requestId']); t3=marks['T3']
            doc['request']=req; doc['t2T3Checks']={'sameRequestId':t2['detail']['requestId']==t3['detail']['requestId'],'sameTargetBoard':req['boardId']==env.board==t3['detail']['boardId'],'t2EqualsRequestT0':t2['t']==req['t0'],'t3EqualsRequestTDone':t3['t']==req['tDone'],'requestDurationMs':round(req['tDone']-req['t0'],3),'correctedT3Ms':round(req['tDone']-t0,3),'postResponseWaitToT4Ms':round(marks['T4']['t']-req['tDone'],3)}
            # Read-only input witnesses, in same page clock as T0..T9.
            inp=next((e for e in obs.get('inputs',[]) if e.get('type')=='pointerdown' and e.get('isTrusted') is True),None)
            doc['T6Input']=inp['t'] if inp else None
            if mode=='earliest-pan':
                fp=obs.get('firstPan'); doc['T6Pan']=fp['t'] if fp else None
                if fp and inp:
                    doc['T6PanMinusT0']=round(fp['t']-t0,3); doc['T6PanMinusT6Input']=round(fp['t']-inp['t'],3)
                    doc['T8MinusT6Pan']=round(marks['T8']['t']-fp['t'],3); doc['T7MinusT6Pan']=round(marks['T7']['t']-fp['t'],3)
                doc['metricsMs']={k:doc.get(k) for k in ('T6PanMinusT0','T6PanMinusT6Input','T8MinusT6Pan','T7MinusT6Pan') if doc.get(k) is not None}
                guard.check_during_round(); page.wait_for_timeout(400); persist=page.evaluate(CHECK)
                doc['afterInitPersistence']=persist
                end=obs['view']
                doc['notOverwrittenAfterInit']=bool(at_offset(origin,end,base.DRAG_DX)
                    and at_offset(end,persist['view'],0) and at_offset(origin,persist['view'],base.DRAG_DX))
                evidence=page.evaluate("""() => {
                    const O=window.__R4_OBS;
                    O.activeMode='restore'; O.inputEvents=[];
                    return O.viewChanges;
                }""")
                doc['viewChanges']=evidence
                if at_offset(origin,persist['view'],base.DRAG_DX):
                    back=page.evaluate(base.FIND_BLANK_JS,scope)
                    doc['restoreLookup']=back
                    if back['ok']:
                        drag(cdp_send,back['point'],-base.DRAG_DX)
                        page.wait_for_timeout(100)
                returned=page.evaluate(CHECK)
                doc['restoreInputs']=returned['inputs']
                doc['restoredView']=returned['view']
                doc['restored']=bool(at_offset(origin,returned['view'],0)
                    and any(e['type']=='pointerdown' and e['isTrusted'] for e in returned['inputs']))
                doc['valid']=bool(fp and inp and t0<=armedAt<=inp['t']<=fp['firstMoveAt']<=fp['t']
                    and inp['x']==point['x'] and inp['y']==point['y'] and inp['buttons']==1
                    and doc['notOverwrittenAfterInit'] and doc['restored'] and phase=='settled'
                    and all(k in marks for k in ('T7','T8','T9')) and not errs)
            else:
                hits=[c for c in obs.get('selectionChanges',[]) if c.get('t',0)>=armedAt and base.TEXT_CARD in c.get('after',[])]
                selT=hits[0]['t'] if hits else None; doc['T6Select']=selT; doc['selectionChangeAfterRealClick']=hits[:2]
                if selT and inp:
                    doc['T6SelectMinusT0']=round(selT-t0,3); doc['T6SelectMinusT6Input']=round(selT-inp['t'],3)
                    doc['T8MinusT6Select']=round(marks['T8']['t']-selT,3); doc['T7MinusT6Select']=round(marks['T7']['t']-selT,3)
                doc['metricsMs']={k:doc.get(k) for k in ('T6SelectMinusT0','T6SelectMinusT6Input','T8MinusT6Select','T7MinusT6Select') if doc.get(k) is not None}
                guard.check_during_round(); page.wait_for_timeout(500); persist=page.evaluate("() => { const O=window.__R4_OBS; return {view:O.readView(),selected:O.lastSelected.slice(),focused:O.describe(document.activeElement),editingCards:[...document.querySelectorAll('article[data-im=\"card\"][data-card-state=\"editing\"]')].length}; }")
                doc['afterInitPersistence']=persist; doc['notOverwrittenAfterInit']=bool(selT and base.TEXT_CARD in persist['selected'] and persist['editingCards']==0)
                doc['targetTextCardWasInT5']=base.TEXT_CARD in marks['T5']['detail'].get('visibleCardIds',[])
                doc['valid']=bool(selT and inp and doc['notOverwrittenAfterInit'] and 'T8' in marks and 'T7' in marks and doc['targetTextCardWasInT5'])
            doc['formalProbe']={'measurementMode':snap.get('measurementMode'),'diagnosticDecodeBeforeFreeze':snap.get('diagnosticDecode',{}).get('enabled'),'diagnosticDecodeCalls':snap.get('diagnosticDecode',{}).get('calls'),'T7ActiveDecode':marks.get('T7',{}).get('detail',{}).get('activeDecode'),'T8ActiveDecode':marks.get('T8',{}).get('detail',{}).get('activeDecode'),'T7criteria':marks.get('T7',{}).get('detail',{}).get('criteria'),'T8criteria':marks.get('T8',{}).get('detail',{}).get('criteria')}
            # Freeze formal raw before diagnostic, then perform real-browser active-decode diagnostic on same page / same 8 target images.
            doc['rawSnapshotPath']=str(out/'opening.json')
            if mode=='earliest-pan':
                doc['diagnosticDecodeAfterFormal']={'skipped':True}
                targets=marks.get('T8',{}).get('detail',{})
                doc['valid'] = bool(doc['valid'] and snap['diagnosticDecode']['calls']==0
                    and targets.get('activeDecode') is False and targets.get('readyCount')==8
                    and targets.get('stableFrames',0)>=3 and targets.get('targetImageCount')==8)
            else:
                ds,dc=base.run_diagnostic_probe(page,env,out,snap,export); h.write_json(out/'diagnostic-decode.json',ds); doc['diagnosticDecodeAfterFormal']=dc
                doc['openingSummarySha256Formal']=doc['rawSnapshotSha256']
                doc['diagnosticFormalExportSha256Matched']=dc['formalSnapshotSha256']==hashlib.sha256(export.encode('utf-8')).hexdigest()
            doc['pageErrors']=errs[:20]
            guard.check_during_round()
            doc['formalEvidenceComplete']=True
            doc['diagnosticFailureNotFormalInvalid']=False
            # Diagnostic is separate from formal T0..T9 evidence; its own failure must
            # only invalidate diagnostic metadata, not a completed formal raw sample.
    except BaseException as ex:
        guard.end_attempt(error=str(ex)[:300]); doc['errors'].append(str(ex)[:500]); doc['traceback']=traceback.format_exc()[-2500:]
        if isinstance(ex,rg.ResourceLimitAbort): doc['resourceAbort']=str(ex); doc['sampleClassification']=rg.INVALID; doc['valid']=False
        print('[lean R4 ERROR]',mode,traceback.format_exc()[-1700:],flush=True)
    finally:
        try:
            if mon:
                mon.request_stop('r4_lean_complete'); mon.join(timeout=8); ms=mon.summary
                if ms:
                    doc['monitorSummary']={k:ms.get(k) for k in ('sample_count','duration_s','interval_s','status','exceedances','hard_exceedance_count','heuristic_exceedance_count')}
                    doc['monitorFull']=ms
        except Exception: print('monitor stop error',traceback.format_exc()[-200:],flush=True)
        try: doc['ownedShutdown']=guard.shutdown_owned_processes()
        except Exception: print('guard shutdown error',traceback.format_exc()[-200:],flush=True)
        try:
            if env: env.stop()
        except Exception: pass
        guard.end_attempt(error=None if not doc['errors'] else doc['errors'][0][:180]); report=guard.report(); doc['resourceGuard']=report; h.write_json(out/'resource-guard.json',report)
        if report.get('invalidSample') or report.get('outcome')==rg.INVALID:
            doc['valid']=False; doc['sampleClassification']=rg.INVALID; doc['invalidReasons'].append(rg.INVALID+': '+','.join(str(r.get('code')) for r in report.get('abortReasons',[])))
            archive=rg.archive_invalid_attempt(out,'S1-r%d-lean'%i)
            if archive: doc['invalidArchive']=archive
        elif report.get('outcome')==rg.VALID and not doc['errors']: doc['sampleClassification']=rg.VALID
        elif report.get('outcome')=='INVALID_OTHER_ERROR': doc['sampleClassification']='INVALID_OTHER_ERROR'
        # Keep formal measurement validity independent of the post-raw diagnostic tool.
        # A resource-invalid sample is never upgraded; its INVALID_RESOURCE_LIMIT stays.
        doc['formalMeasurementsValid']=bool(report.get('outcome')==rg.VALID and not report.get('invalidSample') and not doc.get('resourceAbort') and doc.get('relativeMs') and doc.get('valid'))
        if doc.get('formalEvidenceComplete') and not doc.get('diagnosticDecodeAfterFormal'):
            doc['diagnosticDecodeAfterFormal']={'measurementMode':'diagnostic-active-decode','errorInDiagnosticToolingOnly':True,'checks':{'diagnosticVerified':False},'section':'UNVERIFIED_DIAGNOSTIC_ONLY'}
        guard.finish()
    doc['endedAt']=h.now_iso(); doc['elapsedWallMs']=round((time.time()-tstart)*1000,1)
    final=Path(doc.get('invalidArchive',out)); h.write_json(final/'round.json',doc); h.write_json(final/'resource-guard.json',guard.report())
    print('[lean R4 done]',mode,'valid',doc.get('valid'),'class',doc.get('sampleClassification'),'relMarks',doc.get('relativeMs'),'metrics',doc.get('metricsMs'),'diag',doc.get('diagnosticDecodeAfterFormal',{}).get('checks'),'errors',doc.get('errors'),flush=True)
    return doc

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--round',type=int,choices=[2,3],required=True)
    ap.add_argument('--dist',default=C.DIST_DEFAULT); ap.add_argument('--src',default=C.SRC_DEFAULT); ap.add_argument('--run-dir',default=str(base.RUN_DEFAULT)); ap.add_argument('--result-dir',default=str(base.RESULT_DEFAULT))
    a=ap.parse_args()
    C.CHROME=os.environ.get('QIO_A3_CHROME',C.CHROME)
    tmp=Path.home()/'AppData/Local/Temp' if os.name=='nt' else Path(tempfile.gettempdir())
    g=rg.ResourceGuard(lease_path=str(tmp/'qio-a3-closeout-r4-lean.lease'))
    doc=lean_round(a.round,a,g); return 0 if doc.get('valid') else 2
if __name__=='__main__': sys.exit(main())
