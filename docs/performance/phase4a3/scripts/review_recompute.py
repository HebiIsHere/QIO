#!/usr/bin/env python3
# Agent E 独立只读复算：4A3 正式 raw + 历史 raw hash/R3。仅标准库；默认不写文件。
# 注：探针/轮摘要值显示精度约 2–3 位小数，percentile 比较容差 0.011；历史 stored ratio 约 5 位小数。
"""用法: python review_recompute.py [--history-worktree PATH] [--json]"""
import argparse, hashlib, json, math, os, statistics as st
from pathlib import Path
HERE = Path(__file__).resolve().parent
P = HERE.parent; DATA = P / 'data'
def load(p): return json.loads(Path(p).read_text(encoding='utf-8'))
def pct(s, q):
    n=len(s); lo=(n-1)*q; a=int(math.floor(lo)); b=min(a+1,n-1)
    return s[a]*(1-(lo-a))+s[b]*(lo-a)
def check(cond, msg, errs):
    if not cond: errs.append(msg)
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--history-worktree'); ap.add_argument('--json', action='store_true'); a=ap.parse_args()
    E=[]; out={}
    rs=load(P/'results-summary.json')
    for sc,n in [('S0',2),('S1',3),('S2',3),('S3',2)]:
        rr=[load(DATA/sc/('r%d'%i)/'round.json') for i in range(1,n+1)]
        check(all(r['valid'] is True and not r['invalidReasons'] and not r['errors'] and not r['pageErrors'] for r in rr), sc+' validity', E)
        for nm,v in rs['scenarios'][sc]['medians'].items():
            if nm not in ('T0','T1','T2','T3','T4','T5','T7','T8','T9') or v is None: continue
            vals=[r['opening']['relativeMs'].get(nm) for r in rr]; vals=[x for x in vals if isinstance(x,(int,float))]
            check(v['values']==[round(x,3) for x in vals] and v['median']==round(st.median(vals),3), sc+' '+nm+' median', E)
        for i,r in enumerate(rr):
            check(rs['scenarios'][sc]['rounds'][i]['marksMs']==r['opening']['relativeMs'], sc+' marks', E)
            t0=r['opening']['marks']['T0']['t']
            check(all(round(m['t']-t0,2)==r['opening']['relativeMs'][k] for k,m in r['opening']['marks'].items()), sc+' relativeMs', E)
            if sc!='S0':
                ov=r['openingValidation']; check(ov['valid'] and all(ov['checks'].values()), sc+' opening checks', E)
                if sc in ('S1','S2'):
                    check(ov['attachmentContentRequestCount']==8 and ov['attachmentContentBytes']==22272382 and not ov['unexpectedAttachmentIds'] and not ov['missingAttachmentIds'], sc+' attachments', E)
            else:
                check(r['opening']['phase']=='timeout' and not (set(r['opening']['marks']) & {'T5','T7','T8','T9'}),'S0 timeout marks',E)
        for i,v in enumerate(rs['scenarios'][sc]['medians'].get('peakRssSumBytes') and [x['monitorSummaryFull']['owned']['peak_rss_sum_bytes'] for x in rr] or []):
            check(v==rs['scenarios'][sc]['medians']['peakRssSumBytes']['values'][i], sc+' peakRss', E)
        print(sc,'rounds',n,'valid OK; medians/relativeMs checked')
    ng=0; nr=0
    for sc in ('S2','S3'):
        for rn in rs['scenarios'][sc]['gestures'].values(): pass
        for r in rs['scenarios'][sc].get('rounds',[]):
            raw=load(DATA/sc/('r%d'%r['round'])/'round.json'); ex=load(DATA/sc/('r%d'%r['round'])/'interaction-export.json')
            for s in ex['segments']:
                se=next(x for x in raw['gestures']['segments'] if x['label']==s['label'])['endSummary']; d=s['deltas']; sd=sorted(d); n=len(d)
                vals={'samples':n,'p50':round(pct(sd,.5),2),'p95':round(pct(sd,.95),2),'p99':round(pct(sd,.99),2),'max':round(sd[-1],2)}
                counts={k:sum(x>t for x in d) for k,t in [('over16_7',16.7),('over33_3',33.3),('over50',50),('over100',100),('over250',250)]}
                check(all(abs(se['raf'][k]-v)<=0.011 for k,v in vals.items()),sc+' '+s['label']+' percentiles',E)
                check(all(se['raf'][k]==v for k,v in counts.items()),sc+' '+s['label']+' strict counts',E)
                check(all(abs(se['raf']['ratios'][k]-round(v/n,6))<1e-9 for k,v in counts.items()),sc+' ratios',E)
                check(se['raf']['thresholdsMs']==[16.7,33.3,50,100,250] and se['raf']['thresholdComparison']=='strictly-greater-than' and 'over32' not in se['raf'], 'threshold semantics', E)
                check(se['ok'] and not se['flags']['hiddenDetected'] and se['discarded']['hiddenFrames']==0 and se['discarded']['nonPositiveIntervals']==0,'segment flags',E)
                ng+=1
        print(sc,'raw rAF segments recomputed OK')
    for sc,n in [('S0',2),('S1',3),('S2',3),('S3',2),('S4',0)]:
        rns=['r%d'%i for i in range(1,n+1)] if n else ['']
        for rn in rns:
            dd=(DATA/sc/rn) if rn else (DATA/sc); ms=load(dd/'monitor-summary.json')
            rows=[json.loads(l) for l in (dd/'monitor.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]; sm=[x for x in rows if x.get('type')=='sample']
            check(len(sm)==ms['sample_count'] and max(x['owned']['rss_sum_bytes'] for x in sm)==ms['owned']['peak_rss_sum_bytes'],sc+' '+rn+' monitor peak',E)
            check(min(x['system']['vm_available_bytes'] for x in sm)==ms['system']['vm_available_min_bytes'], sc+' '+rn+' avail',E)
            mp=(ms.get('measurement_python') or ms.get('monitor_process'))['pid']; check(mp in ms['inputs']['exclude_pids'] and mp==ms['inputs']['measurement_pid'] and all(p.get('pid')!=mp for x in sm for p in x.get('processes',[])), sc+' self excluded',E)
    print('monitor raw peaks/self exclusion checked')
    hr=load(DATA/'history-recompute.json')
    hist=Path(a.history_worktree) if a.history_worktree else HERE.parents[4]/'qio-p4a-comparison'
    if (hist/'docs/performance/phase4a-comparison').exists(): hb=hist/'docs/performance/phase4a-comparison'
    elif hist.exists(): hb=hist
    else: hb=None
    if hb:
        s=0
        for x in hr['inputs']['raw_files']:
            b=(hb/x['path']).read_bytes(); check(hashlib.sha256(b).hexdigest()==x['sha256'] and len(b)==x['bytes'], 'history hash '+x['path'], E); s+=1
        check(s==30,'history 30',E); print('history raw sha256 checked',s)
        for role in ('A1','A2'):
            for i in (1,2,3):
                fr=load(hb/'data'/role/('S4-r%d.json'%i))['rounds'][0]['steps']['S4']['frames']; check(abs(fr['over33_3Ratio']-fr['over33_3']/fr['samples'])<1e-5,'history ratio',E)
    else: print('历史资料位置未找到：跳过 raw hash 校验（可 --history-worktree）')
    out={'errors':E,'segments':ng,'note':'Raw recalculation only; segment count 31 incl S3 6 segs.'}
    print('ERRORS',E[:20], 'count',len(E)); return 1 if E else 0
if __name__=='__main__': raise SystemExit(main())
