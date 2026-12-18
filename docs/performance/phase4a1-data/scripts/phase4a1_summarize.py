# -*- coding: utf-8 -*-
"""Summarize Phase 4A1 real-browser B/T raw probe JSON into committed compact evidence files."""
from __future__ import annotations
import argparse, datetime, json, platform, statistics, sys
from pathlib import Path

def now_iso(): return datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')
def med(vals):
    vals=[v for v in vals if isinstance(v,(int,float))]
    return round(statistics.median(vals),3) if vals else None
def pct(b,t):
    if not isinstance(b,(int,float)) or not isinstance(t,(int,float)) or b==0: return None
    return round((t-b)/b*100.0,2)
def write(p,obj):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True); p.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str),encoding='utf-8')

def compact_sample(s):
    out={'orderIndex':s.get('orderIndex'),'scenario':s.get('scenario'),'version':s.get('version'),'warmup':s.get('warmup'),'round':s.get('round'),'valid':s.get('valid'),'invalidReasons':s.get('invalidReasons'),'errors':s.get('errors'),'startedAt':s.get('startedAt'),'finishedAt':s.get('finishedAt'),'timings':s.get('timings'),'network':s.get('network'),'boardState':s.get('boardState'),'memory':s.get('memory')}
    st=s.get('steps') or {}
    if s.get('scenario')=='A':
        ini=st.get('initial') or {}
        out['initial']={'openToReadyMs':ini.get('openToReadyMs'),'navToReadyMs':ini.get('navToReadyMs'),'imagesOk':ini.get('imagesOk'),'mounted':ini.get('mounted'),'stateSeqBefore':ini.get('stateSeqBefore'),'stateSeqAfter':ini.get('stateSeqAfter'),'noExtraBoardWrite':ini.get('noExtraBoardWrite'),'sameBusinessStateAsReset':ini.get('sameBusinessStateAsReset'),'images':ini.get('images')}
    elif s.get('scenario')=='B':
        ini=st.get('initial') or {}; pa=st.get('panAway') or {}; rt=st.get('return') or {}
        out['initial']={'openToReadyMs':ini.get('openToReadyMs'),'imagesOk':ini.get('imagesOk'),'network':ini.get('network')}
        out['panAway']={'row1Unmounted':pa.get('row1Unmounted'),'row2StillMounted':pa.get('row2StillMounted'),'mountedCount':len(pa.get('mounted') or []),'view':pa.get('view'),'litePaintedCount':(pa.get('lite') or {}).get('paintedCount'),'network':pa.get('network')}
        out['return']={'imagesOk':rt.get('imagesOk'),'readyMsFromPanStart':rt.get('readyMsFromPanStart'),'readyMsFromInputEnd':rt.get('readyMsFromInputEnd'),'mountedCount':len(rt.get('mounted') or []),'view':rt.get('view'),'network':rt.get('network')}
    elif s.get('scenario')=='C':
        ini=st.get('initial') or {}
        out['initial']={'openToReadyMs':ini.get('openToReadyMs'),'imagesOk':ini.get('imagesOk'),'network':ini.get('network'),'view':ini.get('view')}
        for k in ('zoomOut1','zoomIn1','zoomOut2','zoomIn2'):
            v=st.get(k) or {}
            out[k]={'view':v.get('view'),'mountedImageIds':v.get('mountedImageIds'),'imagesReadyOk':v.get('imagesReadyOk'),'litePaintedCount':v.get('litePaintedCount'),'liteImagePaintedIds':v.get('liteImagePaintedIds'),'liteImageColorEvidence':v.get('liteImageColorEvidence'),'liteCanvasPixels':v.get('liteCanvasPixels'),'readyMsFromWheelStart':v.get('readyMsFromWheelStart'),'elapsedMsIncludingQuietWait':v.get('elapsedMsIncludingQuietWait'),'network':v.get('network')}
        out['finalImagesReady']=s.get('finalImagesReady')
    elif s.get('scenario')=='D':
        for k in ('initial','detailOpen1','detailClose','detailOpen2','restore'):
            v=st.get(k) or {}
            if k=='initial': out[k]={'openToReadyMs':v.get('openToReadyMs'),'imagesOk':v.get('imagesOk'),'network':v.get('network')}
            else: out[k]={'detail':v.get('detail'),'readyMsFromClick':v.get('readyMsFromClick'),'closed':v.get('closed'),'coverImagesReady':v.get('coverImagesReady'),'network':v.get('network')}
    return out

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--raw',required=True); ap.add_argument('--out',required=True); ap.add_argument('--t-sha',default=''); ap.add_argument('--h-sha',default=''); ap.add_argument('--b-sha',default='6cf0415ed1be449a15841e0572394e5133f96cc9'); ap.add_argument('--desktop',default=''); ap.add_argument('--regression',default='')
    a=ap.parse_args(); raw=json.loads(Path(a.raw).read_text(encoding='utf-8')); out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    samples=raw['samples']; meta=raw['meta']
    def rows(sc,v,formal=True): return [s for s in samples if s.get('scenario')==sc and s.get('version')==v and (not s.get('warmup') if formal else s.get('warmup'))]
    def metrics(sc,s):
        if sc=='A':
            ini=(s.get('steps') or {}).get('initial') or {}; n=ini.get('network') or {}
            return {'fullContentReads':n.get('fullContentReads'),'contentBytes':n.get('contentBytes'),'verifyReads':n.get('verifyReads'),'metadataReads':n.get('metadataReads'),'cancelledRequests':n.get('cancelledRequests'),'failedRequests':n.get('failedRequests'),'openToReadyMs':ini.get('openToReadyMs'),'navToReadyMs':ini.get('navToReadyMs'),'mounted':ini.get('mounted'),'imagesOk':ini.get('imagesOk'),'noExtraBoardWrite':ini.get('noExtraBoardWrite'),'sameBusinessStateAsReset':ini.get('sameBusinessStateAsReset')}
        if sc=='B':
            st=s.get('steps') or {}; ini=st.get('initial') or {}; rt=st.get('return') or {}; n=s.get('network') or {}
            return {'fullContentReads':n.get('fullContentReads'),'contentBytes':n.get('contentBytes'),'verifyReads':n.get('verifyReads'),'metadataReads':n.get('metadataReads'),'cancelledRequests':n.get('cancelledRequests'),'failedRequests':n.get('failedRequests'),'extraFullContentReadsAfterReturn':s.get('extraFullContentReadsAfterReturn'),'returnFullContentReads':(rt.get('network') or {}).get('fullContentReads'),'returnVerifyReads':(rt.get('network') or {}).get('verifyReads'),'returnContentBytes':(rt.get('network') or {}).get('contentBytes'),'openToReadyMs':s.get('timings',{}).get('allVisibleImagesReadyMs'),'returnImagesReadyMs':s.get('timings',{}).get('returnImagesReadyMs'),'returnImagesReadyFromInputEndMs':s.get('timings',{}).get('returnImagesReadyFromInputEndMs'),'row1Unmounted':(st.get('panAway') or {}).get('row1Unmounted'),'row2StillMounted':(st.get('panAway') or {}).get('row2StillMounted'),'noExtraBoardWrite':(s.get('boardState') or {}).get('noExtraBoardWrite'),'sameBusinessStateAsReset':(s.get('boardState') or {}).get('sameBusinessStateAsReset')}
        if sc=='C':
            st=s.get('steps') or {}; n=s.get('network') or {}
            return {'fullContentReads':s.get('cumulativeFullContentReads'),'contentBytes':s.get('cumulativeContentBytes'),'verifyReads':n.get('verifyReads'),'metadataReads':n.get('metadataReads'),'cancelledRequests':n.get('cancelledRequests'),'failedRequests':n.get('failedRequests'),'openToReadyMs':s.get('timings',{}).get('allVisibleImagesReadyMs'),'zoomOut1LiteReadyMs':s.get('timings',{}).get('zoomOut1LiteReadyMs'),'zoomIn1ImagesReadyMs':s.get('timings',{}).get('zoomIn1ImagesReadyMs'),'zoomOut2LiteReadyMs':s.get('timings',{}).get('zoomOut2LiteReadyMs'),'zoomReturnReadyMs':s.get('timings',{}).get('zoomReturnReadyMs'),'finalImagesReady':s.get('finalImagesReady'),'noExtraBoardWrite':(s.get('boardState') or {}).get('noExtraBoardWrite'),'sameBusinessStateAsReset':(s.get('boardState') or {}).get('sameBusinessStateAsReset')}
        return {}
    perf={}
    for v in ('B','T'):
        doc={'version':v,'generatedAt':now_iso(),'sourceRaw':'raw.json (local ignored run output; compact per-sample evidence below)','measurement':'Playwright browser network events; fullContentReads = GET /api/attachments/{id}/content without verify param and HTTP 200; verifyReads = GET .../content?verify=1; metadataReads = GET /api/attachments/{id}; bytes = Content-Length of full content 200 responses. Warmups excluded from medians.','samples':{},'warmups':{},'medians':{},'n':{}}
        for sc in ('A','B','C'):
            formal=rows(sc,v,True); warm=rows(sc,v,False)
            doc['samples'][sc]=[{'orderIndex':s.get('orderIndex'),'round':s.get('round'),'valid':s.get('valid'),'invalidReasons':s.get('invalidReasons'),'metrics':metrics(sc,s),'memory':s.get('memory'),'boardState':s.get('boardState')} for s in formal]
            doc['warmups'][sc]=[{'orderIndex':s.get('orderIndex'),'valid':s.get('valid'),'metrics':metrics(sc,s)} for s in warm]
            ms=[metrics(sc,s) for s in formal]
            doc['medians'][sc]={k:med([m.get(k) for m in ms]) for k in (ms[0].keys() if ms else [])}
            doc['n'][sc]={'formalValid':sum(1 for s in formal if s.get('valid')),'formalTotal':len(formal),'warmupValid':sum(1 for s in warm if s.get('valid')),'warmupTotal':len(warm)}
        d=[s for s in samples if s.get('scenario')=='D' and s.get('version')==v]
        doc['D']=[compact_sample(s) for s in d]
        perf[v]=doc; write(out/('performance-%s.json'%v),doc)
    # summary comparison
    summary={'generatedAt':now_iso(),'kind':'phase4a1-bt-summary','n':{'A':{'B':perf['B']['n']['A'],'T':perf['T']['n']['A']},'B':{'B':perf['B']['n']['B'],'T':perf['T']['n']['B']},'C':{'B':perf['B']['n']['C'],'T':perf['T']['n']['C']}},'medians':{},'comparison':{},'acceptance':{},'D':{'B':perf['B'].get('D'),'T':perf['T'].get('D')},'notes':[]}
    for sc in ('A','B','C'):
        summary['medians'][sc]={'B':perf['B']['medians'][sc],'T':perf['T']['medians'][sc]}
    A=summary['medians']['A']; Bm=summary['medians']['B']; C=summary['medians']['C']
    summary['comparison']['A']={'fullContentReads':{'B':A['B']['fullContentReads'],'T':A['T']['fullContentReads'],'delta':A['T']['fullContentReads']-A['B']['fullContentReads']},'contentBytes':{'B':A['B']['contentBytes'],'T':A['T']['contentBytes'],'reductionPct':pct(A['B']['contentBytes'],A['T']['contentBytes'])},'openToReadyMs':{'B':A['B']['openToReadyMs'],'T':A['T']['openToReadyMs'],'deltaPct':pct(A['B']['openToReadyMs'],A['T']['openToReadyMs'])}}
    summary['comparison']['B']={'fullContentReads':{'B':Bm['B']['fullContentReads'],'T':Bm['T']['fullContentReads']},'extraFullContentReadsAfterReturn':{'B':Bm['B']['extraFullContentReadsAfterReturn'],'T':Bm['T']['extraFullContentReadsAfterReturn']},'returnVerifyReads':{'B':Bm['B']['returnVerifyReads'],'T':Bm['T']['returnVerifyReads']},'returnImagesReadyMs':{'B':Bm['B']['returnImagesReadyMs'],'T':Bm['T']['returnImagesReadyMs'],'deltaPct':pct(Bm['B']['returnImagesReadyMs'],Bm['T']['returnImagesReadyMs'])},'contentBytes':{'B':Bm['B']['contentBytes'],'T':Bm['T']['contentBytes'],'reductionPct':pct(Bm['B']['contentBytes'],Bm['T']['contentBytes'])}}
    summary['comparison']['C']={'fullContentReads':{'B':C['B']['fullContentReads'],'T':C['T']['fullContentReads'],'targetTMax':12,'idealT':8},'contentBytes':{'B':C['B']['contentBytes'],'T':C['T']['contentBytes'],'reductionPct':pct(C['B']['contentBytes'],C['T']['contentBytes'])},'verifyReads':{'B':C['B']['verifyReads'],'T':C['T']['verifyReads']},'zoomReturnReadyMs':{'B':C['B']['zoomReturnReadyMs'],'T':C['T']['zoomReturnReadyMs'],'deltaPct':pct(C['B']['zoomReturnReadyMs'],C['T']['zoomReturnReadyMs'])}}
    summary['acceptance']={'A_shared8_oneRead':A['T']['fullContentReads']==1 and A['B']['fullContentReads']==8,'A_bytesReductionPct':pct(A['B']['contentBytes'],A['T']['contentBytes']),'A_bytesReductionAtLeast80':(pct(A['B']['contentBytes'],A['T']['contentBytes']) or 0)<=-80.0,'B_panReturnZeroExtraFullReads':Bm['T']['extraFullContentReadsAfterReturn']==0,'B_panReturnVerifyReads':Bm['T']['returnVerifyReads'],'C_twoZoomRoundTripsTotalFullReadsT':C['T']['fullContentReads'],'C_targetAtMost12':C['T']['fullContentReads']<=12,'C_ideal8':C['T']['fullContentReads']==8,'D_detailNoExtraFullReads':all((x.get('detailOpen1') or {}).get('network',{}).get('fullContentReads')==0 and (x.get('detailOpen2') or {}).get('network',{}).get('fullContentReads')==0 for x in perf['T'].get('D',[])),'allFormalValid':all(s.get('valid') for s in samples if not s.get('warmup')),'allSamplesValid':all(s.get('valid') for s in samples)}
    write(out/'performance-summary.json',summary)
    # environment
    env={'generatedAt':now_iso(),'os':platform.platform(),'pythonProbe':sys.version,'node':'v24.11.1','browser':'Microsoft Edge Chromium headless 159.0.4402.55 (Playwright chromium.launch executable_path)','viewportCssPx':list(meta.get('viewport',[1656,1026])),'dpr':meta.get('dpr',1),'measuredBoardViewportCssPx':{'width':1600,'height':900,'note':'actual .board-viewport rect measured in probe samples; window viewport configured 1656x1026'},'backend':'isolated real uvicorn backend from worktree backend/src, temp SQLite under local ignored out/backend-data; QIO_DEV_INSECURE=1 harness transport only (auth enforcement covered by backend tests + desktop real sidecar)','onboarding':'completed via isolated backend APIs with local synthetic fake provider; no real model/network used','fixtures':meta.get('fixtures'),'uploaded':meta.get('uploaded'),'attachmentInfo':meta.get('attachmentInfo'),'sampleOrder':{'A':['B warm','T warm','B1','T1','T2','B2','B3','T3'],'B':['B warm','T warm','B1','T1','T2','B2','B3','T3'],'C':['B warm','T warm','B1','T1','T2','B2','B3','T3'],'D':['T once']},'resetRule':'each sample starts with fresh document navigation about:blank -> app URL in the same persistent browser/context (new JS realm clears module-scope pool); no refresh/restart/context recreation inside a sample; backend board state reset via PUT before each sample','timingDefinitions':{'openToReadyMs':'real click on interactive mode entry -> all expected visible image cards mounted with decoded blob <img> (naturalWidth>0) + 2 rAF','returnImagesReadyMs':'start of return pan gesture -> all 8 image cards decoded again + 2 rAF','zoomOutLiteReadyMs':'first wheel event -> all 8 image cards painted with image color evidence in lite canvas (bounded wait)','zoomReturnReadyMs':'first wheel event of final zoom-in -> all 8 full DOM image cards decoded + 2 rAF','detailReadyMs':'real click on fallback eye -> detail host img decoded (naturalWidth=1200, naturalHeight=6000)'},'networkCounting':'Playwright page response/requestfailed events on isolated backend port; independent of app counters; verify=1 counted separately; metadata GET /api/attachments/{id} counted separately; cancelled = requestfailed with abort/cancel; failed = other requestfailed or >=400 on attachment endpoints','limitations':['short real-browser probe only; no endurance/60min run','memory snapshot is CDP JS heap + DOM counters + blob URL count, not object-level attribution','probe transport uses QIO_DEV_INSECURE=1 harness; real auth enforcement verified by backend tests and desktop real sidecar','B baseline dist is frozen Phase3B accepted dist (429 files, 20,114,318 bytes) served against the same isolated backend as T; B ignores additive version header/verify endpoint','D is T-only correctness run; B detail behavior is covered by component tests and baseline code inspection']}
    write(out/'environment.json',env)
    # build identity
    bi={'generatedAt':now_iso(),'baselineB':{'commit':a.b_sha,'distTreeSha256':meta['buildIdentities']['B']['distTreeSha256'],'distFileCount':meta['buildIdentities']['B']['distFileCount'],'distBytes':meta['buildIdentities']['B']['distBytes'],'note':'frozen Phase3B accepted dist (same production src as baseline 6cf0415e)'},'candidateT':{'productionCommit':a.t_sha or None,'distTreeSha256':meta['buildIdentities']['T']['distTreeSha256'],'distFileCount':meta['buildIdentities']['T']['distFileCount'],'distBytes':meta['buildIdentities']['T']['distBytes'],'note':'Vite production build from frozen worktree production source; hash algorithm: sha256 over sorted relpath + NUL + file sha256 + newline'},'finalDocsCommitH':a.h_sha or None,'hashAlgorithm':'sha256(concat(relpath + NUL + sha256(file) + newline)) over sorted files','probeRawMeta':{'distB':meta.get('distB'),'distT':meta.get('distT'),'backendSrc':meta.get('backendSrc'),'backendPy':meta.get('backendPy')}}
    if a.desktop:
        try:
            d=json.loads(Path(a.desktop).read_text(encoding='utf-8')); bi['desktopT']={'exeSha256':d.get('artifacts',{}).get('exeSha256'),'exeBytes':d.get('artifacts',{}).get('exeBytes'),'sidecarSha256':d.get('artifacts',{}).get('sidecarSha256'),'sidecarBytes':d.get('artifacts',{}).get('sidecarBytes'),'note':'Tauri Release custom-protocol exe built from frozen sink with final dist-T; new backend sidecar built from same backend src'}; bi['candidateT']['desktopExeSha256']=bi['desktopT']['exeSha256']
        except Exception as ex: bi['desktopT']={'error':str(ex)[:160]}
    write(out/'build-identity.json',bi)
    print('WROTE',out)
if __name__=='__main__': main()
