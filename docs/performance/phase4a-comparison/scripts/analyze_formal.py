# -*- coding: utf-8 -*-
"""Read-only statistics from recorded raw rounds. No browser/backend launched."""
import json, pathlib, statistics, argparse
FORMAL=pathlib.Path(r'D:\qio-dev\QIO_Phase4A_Comparison_Formal2')
def load(name):
    p=FORMAL/name/'raw.json'
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else None
def med(vals):
    a=[v for v in vals if isinstance(v,(int,float)) and not isinstance(v,bool)]
    return round(statistics.median(a),3) if a else None
def rg(vals):
    a=[v for v in vals if isinstance(v,(int,float)) and not isinstance(v,bool)]
    return [min(a),max(a)] if a else None
def val(x,*ks,default=None):
    for k in ks:
        if not isinstance(x,dict) or x.get(k) is None: return default
        x=x.get(k)
    return x
NETKEYS=('fullContentReads','fullContentBytes','rangeContentReads','rangeContentBytes','verifyReads','verifyBytes','previewReads','previewBytes','previewPending','totalImageTransferBytes','cancelledRequests','failedRequests','sseReconnects','boardWrites','metadataReads','otherApiReads','eventCount')
def compact_net(v):
    return {k:v.get(k) for k in NETKEYS if k in v}
def summarize_role(sc,role,n):
    raws=[]
    for i in range(1,n+1):
        if sc=='S6': nm=('%s-S6-r%d-cold'%(role,i)) if role=='A2' else ('%s-S6-r%d'%(role,i))
        elif sc=='S1': nm=('%s-S1-r%d-cold'%(role,i)) if role=='A2' else (('%s-S1-r%d-live'%(role,i)) if i==1 else ('%s-S1-r%d'%(role,i)))
        elif sc=='S5': nm='%s-S5'%role; i=1
        elif sc=='S3': nm=(('%s-S3-r%d-cold'%(role,i)) if role=='A2' else ('%s-S3-r%d'%(role,i))) + (('-live') if role=='A1' and i==1 else '')
        else: nm='%s-%s-r%d'%(role,sc,i)
        d=load(nm)
        if d is not None: raws.append((nm,d))
    rows=[]
    for nm,d in raws:
        for s in d.get('rounds',[]):
            rows.append({'raw':nm,'s':s,'mon':d.get('monitorSummary',{})})
    out={'rawNames':[x[0] for x in raws]}
    if not rows: return out
    if sc in ('S1','S6'):
        out['timingsPerRound']=[r['s'].get('timings') for r in rows]
        keys=sorted(set().union(*(v.keys() for v in out['timingsPerRound'] if isinstance(v,dict))))
        out['timingsMedian']={k:med([v.get(k) for v in out['timingsPerRound'] if isinstance(v,dict)]) for k in keys}
        out['timingsRange']={k:rg([v.get(k) for v in out['timingsPerRound'] if isinstance(v,dict)]) for k in keys}
        for key in ('initial','reenter'):
            out[key+'_allCompleteReadyMs']={'values':[round(val(r,'s','steps',key,'timing','browser','allComplete',default=0)-val(r,'s','steps',key,'timing','browser','started',default=0),2) for r in rows if r['s'].get('valid')]}
            out[key+'_allCompleteReadyMs']['median']=med(out[key+'_allCompleteReadyMs']['values'])
            out[key+'_firstValidMs']=[val(r,'s','steps',key,'firstValidMs') for r in rows if r['s'].get('valid')]
            out[key+'_allCompleteAbsMs']=[val(r,'s','steps',key,'timing','browser','allComplete') for r in rows if r['s'].get('valid')]
            out[key+'_clickFirstValidMs']=[round((val(r,'s','steps',key,'timing','readyStartEpoch')+val(r,'s','steps',key,'timing','browser','firstValid',default=0)/1000)-val(r,'s','steps',key,'timing','clickEpoch'),3) for r in rows if r['s'].get('valid') and val(r,'s','steps',key,'timing','browser','firstValid') is not None]
            out[key+'_clickAllCompleteMs']=[round((val(r,'s','steps',key,'timing','readyStartEpoch')+val(r,'s','steps',key,'timing','browser','allComplete',default=0)/1000)-val(r,'s','steps',key,'timing','clickEpoch'),3) for r in rows if r['s'].get('valid') and val(r,'s','steps',key,'timing','browser','allComplete') is not None]
        out['cycle_metrics']=[]
        for r in rows:
            for z in val(r,'s','steps','zoomCycles',default=[]) or []:
                out['cycle_metrics'].append({'raw':r['raw'],'round':z.get('round'),'zoomOutMs':z.get('zoomOutMs'),'zoomInReadyMs':z.get('zoomInReadyMs'),'restoreOk':z.get('restoreOk'),'out':z.get('zoomOut'),'in':z.get('zoomIn'),'lite':{k:z.get('lite',{}).get(k) for k in ('present','painted','domCards')},'netOut':compact_net(z.get('netOut') or {}),'netIn':compact_net(z.get('netIn') or {})})
    out['valid']=[r['s'].get('valid') for r in rows]
    if sc not in ('S1','S6') and out.get('timingsPerRound') is None:
        out['timingsPerRound']=[r['s'].get('timings') for r in rows]
        keys=sorted(set().union(*(v.keys() for v in out['timingsPerRound'] if isinstance(v,dict))))
        out['timingsMedian']={k:med([v.get(k) for v in out['timingsPerRound'] if isinstance(v,dict)]) for k in keys}
        out['timingsRange']={k:rg([v.get(k) for v in out['timingsPerRound'] if isinstance(v,dict)]) for k in keys}
    out['invalidReasons']=[r['s'].get('invalidReasons') for r in rows]
    out['errors']=[r['s'].get('errors') for r in rows]
    out['elapsedWallMs']=[r['s'].get('elapsedWallMs') for r in rows]
    if sc=='S5':
        out['cycles']=[c for r in rows for c in r['s'].get('cycles',[])]
        out['method']=rows[0]['s'].get('method')
        out['backendPids']=[r['s'].get('backendPid') for r in rows]
        # role process summary whole round
        out['processSummary']=rows_process(rows,role)
        return out
    # Raw network summaries/events for steps. Strip verbose rawEvents to compact essential fields only.
    if sc in ('S1','S6'): steps=('initial','reenter','pan','returnInSamePage','repeatPan')
    else: steps=('initial','zoom50','zoom29','zoomRestore100','returnAfterRestore','settled')
    out['network']={}
    for st in steps:
        per=[]
        for r in rows:
            nt=val(r,'s','steps',st,'net')
            if nt:
                dct=compact_net(nt); dct['statuses']={k:nt.get(k) for k in ('verifyStatuses','previewOtherStatuses','previewEndpointUnsupported')}
                dct['previewByTier']=nt.get('previewByTier'); dct['preview200Pairs']=nt.get('preview200Pairs'); dct['cancelled']=nt.get('cancelledRequests'); dct['failed']=nt.get('failedRequests')
                dct['rawName']=r['raw']; per.append(dct)
        keys=sorted(set().union(*(x.keys() for x in per))) if per else []
        out['network'][st]={'perRound':per,'medians':{k:med([x.get(k) for x in per if k not in ('statuses','previewByTier','preview200Pairs','rawName','cancelled','failed')]) for k in keys if k not in ('statuses','previewByTier','preview200Pairs','rawName','cancelled','failed')},'ranges':{k:rg([x.get(k) for x in per if k not in ('statuses','previewByTier','preview200Pairs','rawName','cancelled','failed')]) for k in keys if k not in ('statuses','previewByTier','preview200Pairs','rawName','cancelled','failed')}}
    if sc in ('S2','S3','S4'):
        regs=[x for x in ('region0','region1','region2','region3','regionReturn') if any(val(r,'s','steps',x) for r in rows)]
        out['regions']={}
        for reg in regs:
            per=[]
            for r in rows:
                v=val(r,'s','steps',reg) or {}; nt=v.get('net') or {}
                per.append({'raw':r['raw'],'before':v.get('before'),'after':v.get('after') or v.get('surface'),'net':compact_net(nt),'visibleImageIds':v.get('visibleImageIds'),'panWallMs':val(v,'pan','wallMs'),'panDragged':val(v,'pan','drags'),'measurementWallMs':val(v,'imageReady','measurementWallMs'),'readyAfterPanEndMs':val(v,'imageReady','readyAfterPanEndMs'),'readyOk':val(v,'imageReady','ok'),'firstValidPerfNowMs':val(v,'imageReady','firstValid'),'allCompletePerfNowMs':val(v,'imageReady','allComplete'),'firstValidByCard':val(v,'imageReady','firstByCard'),'pan':v.get('pan')})
            out['regions'][reg]=per
        out['stepDetails']=[]
        for r in rows:
            for st in ('zoom50','zoom29','zoomRestore100','returnAfterRestore'):
                v=val(r,'s','steps',st) or {}; out['stepDetails'].append({'raw':r['raw'],'step':st,'zoom':v.get('zoom'),'surface':v.get('surface'),'lite':{k:v.get('lite',{}).get(k) for k in ('present','painted','domCards')} if v.get('lite') else None,'readyMs':v.get('readyMs'),'readyOk':val(v,'ready','ok'),'expectedVisibleAfterRestore':v.get('expectedVisibleAfterRestore'),'firstByCard':val(v,'ready','firstByCard')})
    out['processSummary']=rows_process(rows,role)
    # memory/browser lifecycle snapshots compact meaningful fields
    mem={}
    for where in ('initial','reenter','zoomRestore100','settled') if sc in ('S1','S6','S2','S3','S4') else ():
        mm=[]
        for r in rows:
            v=val(r,'s','steps',where,'mem') or {}
            if not v: continue
            page=v.get('pageMemory') or {}; urls=page.get('objectUrls') or {}; dec=page.get('decodeCounters') or {}
            mm.append({'raw':r['raw'],'jsHeapUsed':val(page,'jsHeap','used'),'jsHeapTotal':val(page,'jsHeap','total'),'domCounters':v.get('domCounters'),'objectUrls':{k:urls.get(k) for k in ('created','revoked','active','activeBytes','largeActive','smallActive') if k in urls},'decodeCounters':dec})
        mem[where]=mm
    out['browserMemorySnapshots']=mem
    if sc=='S4':
        out['s4']=[]
        for r in rows:
            v=val(r,'s','steps','S4',default=None)
            if v is not None:
                # drop verbose latest card blobs from cycle readyBrowser but keep first timings/all.
                parsed=[]
                for z in v.get('segments',{}).get('zoomCycles',[]):
                    zz={k:z.get(k) for k in ('round','outWallMs','zoomOutWheelMs','outScale','zoomInWallMs','inScale','imagesOk','restoreFromZoomStartMs')}
                    zz['readyFirstValid']=val(z,'readyBrowser','firstValid'); zz['readyAllComplete']=val(z,'readyBrowser','allComplete'); zz['readyStarted']=val(z,'readyBrowser','started'); zz['lite']={k:val(z,'lite',k) for k in ('present','painted','domCards')}
                    parsed.append(zz)
                d={k:v.get(k) for k in ('segments','frames','longTasks','inputs','elapsedMs','returnAttemptMs','viewRestoredWithinPx','initialSurface','returnSurface') if k in v}
                d['segments']=dict(d.get('segments',{})); d['segments']['zoomCycles']=parsed
                d['raw']=r['raw']; out['s4'].append(d)
    return out
def rows_process(rows,role):
    out={k:[] for k in ('rssPeakBytes','rssMedianBytes','privatePeakBytes','privateMedianBytes','cpuMeanPct','cpuMaxPct','systemAvailGiBMin','sysCpuMax','sysCpuMean','sysSwapOutDelta','sysSwapInDelta')}
    for r in rows:
        m=val(r,'mon','byVersion',role,'all',default={}) or {}
        for key,path in [('rssPeakBytes',('rssSumBytes','max')),('rssMedianBytes',('rssSumBytes','median')),('privatePeakBytes',('privateSumBytes','max')),('privateMedianBytes',('privateSumBytes','median')),('cpuMeanPct',('cpuPct','median')),('cpuMaxPct',('cpuPct','max')),('systemAvailGiBMin',('systemAvailGiBMin',)),('sysCpuMax',('sysCpuMax',)),('sysCpuMean',('sysCpuMean',)),('sysSwapOutDelta',('sysSwapOutDelta',)),('sysSwapInDelta',('sysSwapInDelta',))]:
            out[key].append(val((m if len(path)>1 or key in ('rssPeakBytes','rssMedianBytes','privatePeakBytes','privateMedianBytes','cpuMeanPct','cpuMaxPct') else r['mon'].get('system',{})),*path))
    return out
def main(outpath):
    scenarios={}
    cases=[('S6',3),('S1',3),('S2',3),('S4',3),('S5',1),('S3',2)]
    for sc,n in cases:
        scenarios[sc]={'byRole':{role:summarize_role(sc,role,n) for role in ('A1','A2')}}
    pathlib.Path(outpath).write_text(json.dumps(scenarios,ensure_ascii=False,indent=2),encoding='utf-8')
    print('wrote',outpath)
if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--out',default=str(FORMAL/'analysis.json')); main(ap.parse_args().out)
