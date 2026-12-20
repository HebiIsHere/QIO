# -*- coding: utf-8 -*-
"""Build concise results-summary.json from analyze_formal output. Read-only statistics."""
import json, pathlib, statistics, argparse
def med(vals):
    a=[v for v in vals if isinstance(v,(int,float)) and not isinstance(v,bool)]
    return round(statistics.median(a),3) if a else None
def rng(vals):
    a=[v for v in vals if isinstance(v,(int,float)) and not isinstance(v,bool)]
    return [min(a),max(a)] if a else None
def main(src,out):
    d=json.loads(pathlib.Path(src).read_text(encoding='utf-8')); s={'schema':'qio-phase4a-comparison-results-v1','note':'Medians of actual formal rounds; no imputed values. UNVERIFIED fields are explicit. See raw data for per-round values.','scenarios':{}}
    for sc in ('S1','S2','S3','S4','S5','S6'):
        s['scenarios'][sc]={}
        for role in ('A1','A2'):
            a=d[sc]['byRole'][role]; o={'rawNames':a.get('rawNames'),'valid':a.get('valid'),'invalidReasons':a.get('invalidReasons'),'errors':a.get('errors')}
            if sc in ('S1','S6'):
                o['timings']={'median':a.get('timingsMedian'),'range':a.get('timingsRange'),'perRound':a.get('timingsPerRound')}
                o['network']={}
                for st in ('initial','reenter','pan','returnInSamePage','repeatPan'):
                    n=a['network'][st]['medians']; o['network'][st]={k:n.get(k) for k in ('eventCount','fullContentReads','fullContentBytes','verifyReads','previewReads','previewPending','previewBytes','totalImageTransferBytes','cancelledRequests','failedRequests','uniquePreviewPairs','duplicatePreviewDownloads')}
                o['cycles']=a.get('cycle_metrics')
            elif sc in ('S2','S3'):
                o['timings']={'median':a.get('timingsMedian'),'range':a.get('timingsRange'),'perRound':a.get('timingsPerRound')}
                o['initialNetwork']={k:a['network']['initial']['medians'].get(k) for k in ('eventCount','fullContentReads','fullContentBytes','verifyReads','previewReads','previewPending','previewBytes','totalImageTransferBytes','cancelledRequests','failedRequests')}
                o['regions']={}
                for reg,rows in a.get('regions',{}).items():
                    o['regions'][reg]={'panWallMsMedian':med([x.get('panWallMs') for x in rows]),'measurementWallMsMedian':med([x.get('measurementWallMs') for x in rows]),'readyOk':[x.get('readyOk') for x in rows],'visibleImageCounts':[len(x.get('visibleImageIds') or []) for x in rows],'fullContentReads':med([x['net'].get('fullContentReads') for x in rows]),'previewReads':med([x['net'].get('previewReads') for x in rows]),'previewPending':med([x['net'].get('previewPending') for x in rows]),'verifyReads':med([x['net'].get('verifyReads') for x in rows]),'cancelledRequests':med([x['net'].get('cancelledRequests') for x in rows])}
                o['zoomSteps']=[{'raw':x['raw'],'step':x['step'],'zoom':x.get('zoom'),'surfaceScale':(x.get('surface') or {}).get('scale'),'readyMs':x.get('readyMs'),'readyOk':x.get('readyOk'),'lite':x.get('lite'),'expectedVisibleAfterRestoreCount':len(x.get('expectedVisibleAfterRestore') or [])} for x in a.get('stepDetails',[])]
                o['settledNetwork']={k:a['network']['settled']['medians'].get(k) for k in ('eventCount','fullContentReads','fullContentBytes','verifyReads','previewReads','previewPending','previewBytes','totalImageTransferBytes','cancelledRequests','failedRequests')}
                o['browserMemorySnapshots']=a.get('browserMemorySnapshots')
            elif sc=='S4':
                o['timings']={'median':a.get('timingsMedian'),'range':a.get('timingsRange')}
                o['rounds']=[]
                for x in a.get('s4',[]):
                    fr=x.get('frames') or {}; lt=x.get('longTasks') or {}; seg=x.get('segments') or {}
                    o['rounds'].append({'raw':x.get('raw'),'frames':{k:fr.get(k) for k in ('samples','medianMs','p95Ms','p99Ms','over33_3','over33_3Ratio','over50','over50Ratio','over100','maxMs','avgGapMs','durationMs')},'longTasks':{k:lt.get(k) for k in ('supported','count','maxMs','totalMs')},'pan5s':{k:seg.get('pan5s',{}).get(k) for k in ('drags','wallMs')},'zoom5s':{k:seg.get('zoom5s',{}).get(k) for k in ('events','wallMs','endScaleBeforeRestore')},'drag3s':{'wallMs':seg.get('drag3s',{}).get('wallMs'),'ok':(seg.get('drag3s',{}).get('result') or {}).get('ok')},'zoomCycles':[{k:z.get(k) for k in ('round','outWallMs','zoomOutWheelMs','outScale','zoomInWallMs','inScale','imagesOk','restoreFromZoomStartMs')} | {'lite':{k:(z.get('lite') or {}).get(k) for k in ('present','painted','domCards')}} for z in seg.get('zoomCycles',[])],'viewRestoredWithinPx':x.get('viewRestoredWithinPx')})
                o['frameMedians']={k:med([x['frames'].get(k) for x in o['rounds']]) for k in ('samples','medianMs','p95Ms','p99Ms','over33_3','over33_3Ratio','over50','over50Ratio','over100','maxMs')}
                o['longTaskMedians']={k:med([x['longTasks'].get(k) for x in o['rounds']]) for k in ('count','maxMs','totalMs')}
                o['inputToFrameLatency']='UNVERIFIED'; o['stopInputToStable']='UNVERIFIED'
            elif sc=='S5':
                o['method']=a.get('method'); o['cycles']=[]
                for c in a.get('cycles',[]):
                    o['cycles'].append({'cycle':c['cycle'],'browserReadyMs':c['browserReadyMs'],'exited':c['exited'],'dwellSeconds':c['dwellSeconds'],'initialRssMiB':round(c['initial']['resource']['testedRssBytes']/2**20,1),'exit60RssMiB':round(c['exit60']['resource']['testedRssBytes']/2**20,1),'afterDwellRssMiB':round(c['afterDwell']['resource']['testedRssBytes']/2**20,1),'afterDwellPrivateMiB':round(c['afterDwell']['resource']['testedPrivateBytes']/2**20,1),'afterDwellCpuPct':c['afterDwell']['resource']['testedCpuPct'],'jsHeapUsedMiB':round(c['afterDwell']['pageMemory']['jsHeap']['used']/2**20,1),'objectUrls':{k:c['afterDwell']['pageMemory']['objectUrls'].get(k) for k in ('created','revoked','active','activeBytes')},'domNodes':c['afterDwell']['domCounters']['nodes'],'net':{k:c['net'].get(k) for k in ('eventCount','fullContentReads','fullContentBytes','verifyReads','previewReads','previewPending','previewBytes','totalImageTransferBytes','cancelledRequests','failedRequests')}})
                o['urlLeak']='UNVERIFIED: active URL count 0 after exit, but no address/history/storage URL string probe'
            o['processSummary']=a.get('processSummary')
            s['scenarios'][sc][role]=o
    pathlib.Path(out).write_text(json.dumps(s,ensure_ascii=False,indent=2),encoding='utf-8'); print('wrote',out)
if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--src',default=r'D:\qio-dev\QIO_Phase4A_Comparison_Formal2\analysis.json'); ap.add_argument('--out',default=r'D:\qio-dev\worktrees\qio-p4a-comparison\docs\performance\phase4a-comparison\results-summary.json'); a=ap.parse_args(); main(a.src,a.out)
