#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only closeout verification: scoped changes, raw hashes, recomputation, and docs/index consistency."""
from __future__ import annotations
import hashlib, json, subprocess, sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
REPO=ROOT.parents[2]
BASE='f339ef2cd65b7fab2904625aebd59e83a0b62ffc'
PROD='5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f'

def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def git(*args): return subprocess.check_output(['git','-C',str(REPO),*args]).decode('utf-8').strip()

def check():
    allowed_files={'docs/performance/phase4a3/REPORT.md','docs/performance/phase4a3/opening-performance.md','docs/performance/phase4a3/resource-lifecycle.md','docs/performance/phase4a3/phase4b-recommendations.md','docs/performance/phase4a3/independent-review.md','docs/performance/phase4a3/results-summary.json','docs/status.md','docs/performance/phase4a3/closeout-corrections.md'}
    allowed_dirs=('docs/performance/phase4a3/scripts/', 'docs/performance/phase4a3/data/closeout/')
    status=subprocess.check_output(['git','-C',str(REPO),'status','--short','--untracked-files=all']).decode('utf-8').rstrip('\r\n')
    changed=[]
    for line in status.splitlines():
        p=line[3:].strip() if len(line)>=4 else ''
        if not p: continue
        if p in allowed_files or any(p.startswith(d) for d in allowed_dirs): changed.append(p)
        else: raise AssertionError('disallowed changed path: '+p)
    print('allowed changed paths',len(changed))
    for args in [('diff','--exit-code',PROD,'--','frontend','backend','.github'),('diff','--exit-code',BASE,'--','frontend','backend','.github','backend/tests','frontend/tests','scripts')]:
        result=subprocess.run(['git','-C',str(REPO),*args],capture_output=True,text=True)
        assert result.returncode==0, ('scope diff failed',args,result.stderr[:300])
    print('zero changes in production / formal tests / dependencies / config / CI workflows')
    old_data=git('diff','--name-only',BASE,'--','docs/performance/phase4a3/data').splitlines()
    old_data=[x for x in old_data if '/data/closeout/' not in x]
    assert not old_data, ('old data changed',old_data[:8])
    print('zero modifications under historical data S0-S4, history-recompute, evidence')
    # Ensure docs diff only status P133 paragraph (if status updated).
    sys.path.insert(0,str(HERE))
    import closeout_r1_recompute as r1
    data=r1.recompute(ROOT/'data')
    saved=json.loads((ROOT/'data/closeout/r1-opening-recompute.json').read_text(encoding='utf-8'))
    assert data==saved, 'R1 recomputation is not identical to persisted evidence'
    print('R1 recompute identical all 10 rounds; request medians', {k:item['medians']['requestDurationMs']['median'] for k,item in saved['scenarios'].items()})
    for k,v in saved['scenarios'].items():
        for row in v['rounds']:
            raw=json.loads((ROOT/row['rawPath']).read_text(encoding='utf-8'))
            assert row['rawSha256']==sha(ROOT/row['rawPath'])
            q=next(x for x in raw['requests'] if x['id']==row['targetRequest']['id'] and x['kind']=='board-state' and x['method']=='GET')
            t0=next(m['t'] for m in raw['marks'] if m['name']=='T0' and m['source']=='auto')
            t4=next(m['t'] for m in raw['marks'] if m['name']=='T4' and m['source']=='auto')
            assert q['boardId']==raw['config']['boardId']
            assert round(q['tDone']-q['t0'],3)==row['requestDurationMs']
            assert round(q['tDone']-t0,3)==row['correctedT3Ms']
            assert round(t4-q['tDone'],3)==row['postResponseWaitToT4Ms']
    print('R1 formulas independently checked per round; raw SHA stable')
    import closeout_recompute_r4 as r4
    a=r4.r4_audit()
    saved4=json.loads((ROOT/'data/closeout/r4-closeout-recompute.json').read_text(encoding='utf-8'))
    for entry in a['roundFileInventory']:
        p=ROOT/'data/closeout'/entry['artifactsDir']
        if (p/'opening.json').exists():
            assert entry['rawFileSha256']==sha(p/'opening.json')
            present=next(x for x in saved4['r4'] if x['artifactsDir']==entry['artifactsDir'])
            assert present['rawFileSha256']==entry['rawFileSha256']
            assert present['wrapperRoundErrors']==entry['errors']
    valid_dirs=[x['artifactsDir'] for x in a['roundFileInventory'] if x['category']=='valid-real-input']
    assert valid_dirs==['S1/r3'], valid_dirs
    s1=ROOT/'data/closeout/S1'
    normal_rounds=list(s1.glob('r*/round.json'))
    assert [p.parent.name for p in normal_rounds]==['r3'], normal_rounds
    print('R4 round categories', {k:sum(x['category']==k for x in a['roundFileInventory']) for k in sorted(set(x['category'] for x in a['roundFileInventory']))})
    raw=json.loads((s1/'r3/opening.json').read_text(encoding='utf-8'))
    rd=json.loads((s1/'r3/round.json').read_text(encoding='utf-8'))
    t0=next(m['t'] for m in raw['marks'] if m['name']=='T0' and m['source']=='auto')
    t8=next(m['t'] for m in raw['marks'] if m['name']=='T8' and m['source']=='auto')
    ev=next(x for x in raw['marks'] if x['name']=='T2' and x['source']=='auto'); ev3=next(x for x in raw['marks'] if x['name']=='T3' and x['source']=='auto')
    req=next(x for x in raw['requests'] if x['id']==ev['detail']['requestId'])
    assert ev['t']==req['t0'] and ev3['t']==req['tDone'] and ev['detail']['requestId']==ev3['detail']['requestId']==req['id']
    assert req['boardId']==ev['detail']['boardId']==ev3['detail']['boardId']==raw['config']['boardId']
    assert round(req['tDone']-req['t0'],3)==rd['t2T3Checks']['requestDurationMs']
    assert round(req['tDone']-t0,3)==rd['t2T3Checks']['correctedT3Ms']
    assert round(next(m['t'] for m in raw['marks'] if m['name']=='T4')-req['tDone'],3)==rd['t2T3Checks']['postResponseWaitToT4Ms']
    assert round(rd['T6Select']-t0,3)==rd['metricsMs']['T6SelectMinusT0']
    assert round(rd['T6Select']-rd['T6Input'],3)==rd['metricsMs']['T6SelectMinusT6Input']
    assert round(t8-rd['T6Select'],3)==rd['metricsMs']['T8MinusT6Select']
    assert rd['T6Input']<rd['T6Select']<t8
    assert raw['measurementMode']=='formal-passive-load-and-visibility' and raw['diagnosticDecode']['calls']==0 and not raw['diagnosticDecode']['enabled']
    d=json.loads((s1/'r3/diagnostic-decode.json').read_text(encoding='utf-8'))
    assert d['diagnosticDecode']['calls']==len(d['diagnosticDecode']['entries'])==8
    assert rd['diagnosticDecodeAfterFormal']['formalSnapshotSha256']==rd['rawSnapshotSha256']
    assert rd['valid'] is True and rd['sampleClassification']=='VALID_RESOURCE_GUARD_OK'
    print('final valid R4 S1 metrics',rd['metricsMs'],'T2/T3 request duration',rd['t2T3Checks']['requestDurationMs'])
    s=json.loads((ROOT/'results-summary.json').read_text(encoding='utf-8'))
    orig=json.loads(git('show',BASE+':docs/performance/phase4a3/results-summary.json'))
    extra=set(s)-set(orig)
    assert extra=={'closeoutCorrections'},extra
    for k in orig:
        assert s[k]==orig[k], 'original summary key unexpectedly modified: '+k
    cc=s['closeoutCorrections']
    assert cc['productionBaseline']==PROD and cc['b2Decision']['currentPriority']=='RESEARCH'
    assert cc['r1']['byScenario']['S1']['requestDurationMs']['median']==7.7
    rpt=(ROOT/'REPORT.md').read_text(encoding='utf-8'); b2=(ROOT/'phase4b-recommendations.md').read_text(encoding='utf-8'); c=(ROOT/'closeout-corrections.md').read_text(encoding='utf-8')
    assert 'B2（RESEARCH' in rpt or 'B2 从 P2 降为 RESEARCH' in rpt
    assert 'RESEARCH' in b2 and '0.12–0.33s及10%–30%预期撤回' in b2
    assert '全量测试' in c and '没有生产代码、正式测试、依赖或配置修改' in c
    print('original results-summary historic keys unchanged; closeoutCorrections appended; current docs contain corrected B2/R4')
    return len(changed)

if __name__=='__main__':
    n=check(); print('ALL CLOSEOUT READ-ONLY CHECKS PASSED; changed paths',n)
