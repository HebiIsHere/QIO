from __future__ import annotations
import sys, json, argparse, copy, math, hashlib, re
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

SIG_FIELDS=['cards','groups','links','content','meta','version','participation','hidden','bookmarked','folded','geometry']
def stable_core(st):
    st=st or {}
    out={}
    out['cards']=[c.get('id') for c in st.get('cards',[])]
    out['groups']=[g.get('id') for g in st.get('groups',[])]
    out['links']=[l.get('id') for l in st.get('links',[])]
    out['content']=[[c.get('id'),c.get('kind'),c.get('content')] for c in st.get('cards',[])]
    out['meta']=[[c.get('id'),json.dumps(c.get('meta',{}),sort_keys=True,ensure_ascii=False)] for c in st.get('cards',[])]
    out['version']=[[c.get('id'),c.get('version')] for c in st.get('cards',[])]
    out['participation']=[[c.get('id'),c.get('participation'),c.get('checked')] for c in st.get('cards',[])]
    out['hidden']=[[c.get('id'),bool(c.get('hidden'))] for c in st.get('cards',[])]
    out['bookmarked']=[[c.get('id'),bool(c.get('bookmarked'))] for c in st.get('cards',[])]
    out['folded']=[[c.get('id'),bool(c.get('folded'))] for c in st.get('cards',[])]
    out['geometry']=[[c.get('id'),round(float(c.get('x',0)),4),round(float(c.get('y',0)),4),round(float(c.get('w',0)),4),round(float(c.get('h',0)),4)] for c in st.get('cards',[])]
    out['groups_full']=st.get('groups',[])
    out['links_full']=st.get('links',[])
    out['state_version']=st.get('version'); out['participationVersion']=st.get('participationVersion'); out['selection']=st.get('selection')
    return out
def digest(core):
    return {k:hashlib.sha256(json.dumps(core.get(k),sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:16] for k in SIG_FIELDS+['selection']}

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    fx=fixture_probe()
    fx['groups']=[{'id':'g1','name':'分组甲：纯查看保护','defaultName':False,'ordered':False,'x':340,'y':500,'w':640,'h':260,'members':['c0001'],'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1}]
    fx['links']=[{'id':'l1','src':'c0001','dst':'c0003','direction':True,'meaning':'验收关系','deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1}]
    res={}
    with sync_playwright() as pw:
      with Session(pw, Path(a.dist), copy.deepcopy(fx), viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':1.0}, settle_ms=2400) as s:
        s.page.wait_for_timeout(1400)
        start=copy.deepcopy(s.state.state); c0=stable_core(start); d0=digest(c0)
        base_saved=len(s.state.saved); base_posts=len(s.state.posts)
        steps=[]
        def check(label, st=None):
            st=st if st is not None else s.state.state; c=stable_core(st); d=digest(c)
            diff=[k for k in SIG_FIELDS if d.get(k)!=d0.get(k)]
            if c0.get('state_version')!=c.get('state_version'): diff.append('state_version')
            if c0.get('selection')!=c.get('selection'): diff.append('selection')
            row={'label':label,'diff':diff,'changed':bool(diff),'savedWrites':len(s.state.saved)-base_saved,'newPosts':len(s.state.posts)-base_posts,'digest':d}
            steps.append(row); print(a.tag,'17.3',json.dumps({k:row[k] for k in ['label','diff','savedWrites','newPosts']},ensure_ascii=False),flush=True); return c
        drag(s,[60,700],[360,580],steps=10,delay_ms=15); s.page.wait_for_timeout(350); check('pan_once')
        drag(s,[1100,700],[700,600],steps=10,delay_ms=15); s.page.wait_for_timeout(350); check('pan_again')
        s.page.mouse.move(640,400); s.page.mouse.wheel(0,-300); s.page.wait_for_timeout(350); check('wheel_in')
        s.page.mouse.wheel(0,240); s.page.wait_for_timeout(350); check('wheel_out')
        s.page.mouse.wheel(0,300); s.page.wait_for_timeout(450); check('wheel_out_far')
        s.page.locator('[data-im="view-all"]').first.click(); s.page.wait_for_timeout(900); va=s.view(); check('view_all')
        zl=safe_wheel_to_scale(s,0.40,anchor=(640,400)); s.page.wait_for_timeout(450); check('at_040_lite'); snap_l=s.snap()
        zr=safe_wheel_to_scale(s,1.0,anchor=(640,400)); s.page.wait_for_timeout(750); check('back_100'); snap_r=s.snap()
        board_ui=s.page.evaluate("() => ({buttons:[...document.querySelectorAll('button')].map(b=>(b.getAttribute('data-im')||'')+'|'+b.getAttribute('aria-label')+'|'+(b.textContent||'').trim().slice(0,24)).filter(x=>x.includes('板')||x.includes('话题')).slice(0,25)})")
        print(a.tag,'boardUI',json.dumps(board_ui,ensure_ascii=False)[:1200])
        res={'start':{'digest':d0,'saved':base_saved},'steps':steps,'afterViewAll':va,'boardUI':board_ui,'finalDiff':steps[-1]['diff'],'imagesStart':[[c.get('id'),(c.get('meta') or {}).get('display')] for c in start.get('cards',[])],'imagesEnd':[[c.get('id'),(c.get('meta') or {}).get('display')] for c in s.state.state.get('cards',[])],'savedOps':[{'method':w['method'],'path':w['path'],'reason':(w.get('body') or {}).get('reason')} for w in s.state.saved]}
        res['latedom']={'lowDom':snap_l.get('domIds'),'restoredDom':snap_r.get('domIds'),'lowLitePixels':snap_l.get('litePixels'),'lowCanvas':snap_l.get('allCanvases')}
    (out/(a.tag+'-biz-data.json')).write_text(json.dumps(res,ensure_ascii=False,indent=2,default=str),encoding='utf8')
    print('SUMMARY',a.tag,'changed_steps',[r['label'] for r in steps if r['diff']],'savedOps',[(o['method'],o['reason']) for o in res['savedOps']])
if __name__=='__main__': main()