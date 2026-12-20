# -*- coding: utf-8 -*-
"""Copy compact, sanitized raw evidence from runtime into the deliverable tree.
No browser/backend launched. Removes local absolute paths and duplicated per-round monitor summaries.
"""
import json, pathlib, argparse, re, shutil
HERE=pathlib.Path(__file__).resolve().parent
DELIV=HERE.parent
DEFAULT_RUN=pathlib.Path(r'D:\qio-dev\QIO_Phase4A_Comparison_Formal2')
MAP={
 'A1':[('S6','A1-S6-r1','S6-r1'),('S6','A1-S6-r2','S6-r2'),('S6','A1-S6-r3','S6-r3'),
       ('S1','A1-S1-r1-live','S1-r1'),('S1','A1-S1-r2','S1-r2'),('S1','A1-S1-r3','S1-r3'),
       ('S2','A1-S2-r1','S2-r1'),('S2','A1-S2-r2','S2-r2'),('S2','A1-S2-r3','S2-r3'),
       ('S4','A1-S4-r1','S4-r1'),('S4','A1-S4-r2','S4-r2'),('S4','A1-S4-r3','S4-r3'),
       ('S5','A1-S5','S5-group'),('S3','A1-S3-r1-live','S3-r1'),('S3','A1-S3-r2','S3-r2')],
 'A2':[('S6','A2-S6-r1-cold','S6-r1'),('S6','A2-S6-r2-cold','S6-r2'),('S6','A2-S6-r3-cold','S6-r3'),
       ('S1','A2-S1-r1-cold','S1-r1'),('S1','A2-S1-r2-cold','S1-r2'),('S1','A2-S1-r3-cold','S1-r3'),
       ('S2','A2-S2-r1','S2-r1'),('S2','A2-S2-r2','S2-r2'),('S2','A2-S2-r3','S2-r3'),
       ('S4','A2-S4-r1','S4-r1'),('S4','A2-S4-r2','S4-r2'),('S4','A2-S4-r3','S4-r3'),
       ('S5','A2-S5','S5-group'),('S3','A2-S3-r1-cold','S3-r1'),('S3','A2-S3-r2-cold','S3-r2')]
}
def sanitize(obj):
    if isinstance(obj,dict):
        out={}
        for k,v in obj.items():
            if k in ('monitorSummarySoFar','traceback','rawEvents'): continue
            out[k]=sanitize(v)
        return out
    if isinstance(obj,list): return [sanitize(x) for x in obj]
    if isinstance(obj,str):
        s=obj.replace('D:\\qio-dev\\QIO_Phase4A_Comparison_Formal2','<runtime>/formal').replace('D:/qio-dev/QIO_Phase4A_Comparison_Formal2','<runtime>/formal')
        s=s.replace('D:\\qio-dev\\QIO_Phase4A_Comparison_Run','<runtime>/fixtures').replace('D:/qio-dev/QIO_Phase4A_Comparison_Run','<runtime>/fixtures')
        s=s.replace('D:\\qio-dev\\worktrees\\qio-p4a-comparison','<repo>').replace('D:/qio-dev/worktrees/qio-p4a-comparison','<repo>')
        s=s.replace('D:\\qio-dev\\worktrees\\qio-p4a1-lead','<repo-A1-worktree>').replace('D:\\qio-dev\\worktrees\\qio-p4a2-lead','<repo-A2-worktree>')
        s=s.replace('D:\\qio-dev\\QIO_Phase4A2_Acceptance','<reused-builds>').replace('D:/qio-dev/QIO_Phase4A2_Acceptance','<reused-builds>')
        s=s.replace('C:\\Users\\zxy\\AppData\\Local\\Programs\\Python\\Python312','<python312>').replace('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe','<chrome>')
        return s
    return obj
def main(run):
    for role,items in MAP.items():
        outdir=DELIV/'data'/role; outdir.mkdir(parents=True,exist_ok=True)
        for sc,srcname,dstname in items:
            p=run/srcname/'raw.json'
            if not p.exists(): print('MISSING',p); continue
            d=json.loads(p.read_text(encoding='utf-8'))
            d=sanitize(d)
            # Keep only the single formal round and final monitor raw. Drop per-round duplicate summary.
            (outdir/(dstname+'.json')).write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding='utf-8')
            print('wrote',role,dstname)
    # compact fixture manifest (no runtime paths)
    for src,dst in [('fixtures-S1S2.json','fixtures-S1S2.json'),('fixtures-S6.json','fixtures-S6.json')]:
        p=run.parent/'QIO_Phase4A_Comparison_Run'/src
        if p.exists(): shutil.copyfile(p,DELIV/'evidence'/dst)
    # screenshots/diagnostic from separate untimed run
    diag=run.parent/'QIO_Phase4A_Comparison_Run'
    for role in ('A1','A2'):
        for nm in ('normal','lite','restored'):
            p=diag/('diag3-'+role)/(nm+'-'+role+'.png')
            if p.exists(): shutil.copyfile(p,DELIV/'evidence'/(nm+'-'+role+'.png'))
        p=diag/('diag3-'+role)/('diagnostic-'+role+'.json')
        if p.exists():
            d=sanitize(json.loads(p.read_text(encoding='utf-8')))
            (DELIV/'evidence'/('diagnostic-'+role+'.json')).write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding='utf-8')
if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--run',default=str(DEFAULT_RUN)); main(pathlib.Path(ap.parse_args().run))
