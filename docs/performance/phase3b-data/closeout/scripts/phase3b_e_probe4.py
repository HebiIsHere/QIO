from __future__ import annotations
import sys, json, argparse, copy, time, traceback, math
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

SCALES=['100','60','50','44','40','30','25','15','10','viewall']

def read_sel(s):
    return s.page.evaluate("() => [...document.querySelectorAll('article[data-im=\"card\"]')].filter(e=>e.classList.contains('selected')).map(e=>e.getAttribute('data-card-id'))")

def point_on_card(s, raw, cid, view=None, vp=None, fx=None, off=(0.5,0.5)):
    snap=s.snap(); vp=vp or snap['vp']; v=view or s.view() or {'x':0,'y':0,'scale':1}
    c=next(x for x in raw['cards'] if x['id']==cid)
    return [vp['x']+c['x']*v['scale']+v['x']+c['w']*v['scale']*off[0], vp['y']+c['y']*v['scale']+v['y']+c['h']*v['scale']*off[1]]

def get_scale(s, spec):
    if spec=='viewall':
        btn=s.page.locator('[data-im="view-all"]').first; btn.click(timeout=4000); s.page.wait_for_timeout(900); return s.view()
    target=int(spec)/100.0
    if abs(float(s.view()['scale'])-target)<0.005: return s.view()
    return safe_wheel_to_scale(s, target, anchor=(640,400))

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); ap.add_argument('--scales',default=','.join(SCALES)); ap.add_argument('--only',default=''); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    fx=fixture_probe(); rows=[]
    with sync_playwright() as pw:
      def fresh(view):
        return Session(pw, Path(a.dist), copy.deepcopy(fx), viewport=(1280,800), dpr=1.0, saved_view=view, settle_ms=2600)
      for spec in [x.strip() for x in a.scales.split(',') if x.strip()]:
        init={'x':0,'y':0,'scale':(int(spec)/100.0 if spec!='viewall' else 1.0)}
        # 1 click c0001
        with fresh(init) as s:
            v=get_scale(s,spec); snap=s.snap(); c=snap['frames'].get('c0001');
            pt=point_on_card(s,fx,'c0001',v,snap['vp'])
            # only click if point inside viewport
            inside = snap['vp']['x']<=pt[0]<=snap['vp']['x']+snap['vp']['w'] and snap['vp']['y']<=pt[1]<=snap['vp']['y']+snap['vp']['h']
            got={'scale':spec,'measuredScale':round(v['scale'],5),'domIds':snap['domIds'],'view':v}
            if inside:
                s.page.mouse.click(pt[0],pt[1]); s.page.wait_for_timeout(800)
                got.update({'click_pt':[round(pt[0],1),round(pt[1],1)],'selDOM':read_sel(s),'storeSel':s.state.state.get('selection'),'saved':len(s.state.saved),'reasons':[w['body'].get('reason') for w in s.state.saved],'toolbar':bool(s.snap().get('toolbar'))})
            else: got['click_outside']=True
            s.shot(out/(a.tag+'-r1-'+spec+'-click.png')); rows.append(got); print(a.tag,'click',spec,json.dumps({k:got.get(k) for k in ['measuredScale','domIds','selDOM','storeSel','saved','reasons']},ensure_ascii=False),flush=True)
        # 2 drag c0001 by +120,+80 screen
        with fresh(init) as s:
            v=get_scale(s,spec); snap=s.snap(); pt=point_on_card(s,fx,'c0001',v,snap['vp']); vp=snap['vp']
            got={'scale':spec,'measuredScale':round(v['scale'],5),'domIds':snap['domIds']}
            if vp['x']<=pt[0]<=vp['x']+vp['w'] and vp['y']<=pt[1]<=vp['y']+vp['h']:
                s.page.mouse.move(pt[0],pt[1]); s.page.wait_for_timeout(80); s.page.mouse.down(); s.page.wait_for_timeout(100)
                ddx=100*v['scale']; ddy=60*v['scale']
                for i in range(1,10): s.page.mouse.move(pt[0]+ddx*i/9,pt[1]+ddy*i/9); s.page.wait_for_timeout(40)
                s.page.mouse.up()
                for _w in range(35):
                    s.page.wait_for_timeout(200)
                    _c=next(x for x in s.state.state['cards'] if x['id']=='c0001')
                    if abs(_c['x']-60)>1 or abs(_c['y']-60)>1 or any((w['body'].get('reason')=='移动卡片') for w in s.state.saved): break
                s.page.wait_for_timeout(300); v2=s.view(); c1=next(x for x in s.state.state['cards'] if x['id']=='c0001')
                exp=[round(60+100,1),round(60+60,1)]
                got.update({'drag_pt':[round(pt[0],1),round(pt[1],1)],'c1':{k:c1[k] for k in ['x','y','w','h']},'expectedApprox':exp,'view':v2,'moved':bool(abs(c1['x']-exp[0])<=2.5 and abs(c1['y']-exp[1])<=2.5),'movedAny':bool(abs(c1['x']-60)>2 or abs(c1['y']-60)>2),'exp':exp,'viewPanned':bool(abs(v2['x']-v['x'])>1 or abs(v2['y']-v['y'])>1),'count':len(s.state.state['cards']),'saved':len(s.state.saved),'reasons':[w['body'].get('reason') for w in s.state.saved],'selDOM':read_sel(s)})
            else: got['outside']=True
            s.shot(out/(a.tag+'-r1-'+spec+'-drag.png')); rows.append(got); print(a.tag,'drag',spec,json.dumps({k:got.get(k) for k in ['measuredScale','c1','viewPanned','moved','saved','reasons']},ensure_ascii=False),flush=True)
        # 3 double-click c0001 text card
        with fresh(init) as s:
            v=get_scale(s,spec); snap=s.snap(); pt=point_on_card(s,fx,'c0001',v,snap['vp']); vp=snap['vp']; got={'scale':spec,'measuredScale':round(v['scale'],5),'domIds':snap['domIds']}
            if vp['x']<=pt[0]<=vp['x']+vp['w'] and vp['y']<=pt[1]<=vp['y']+vp['h']:
                s.page.mouse.dblclick(pt[0],pt[1]); s.page.wait_for_timeout(950)
                st=s.state.state; newids=[x['id'] for x in st['cards'] if x['id'] not in [y['id'] for y in fx['cards']]]
                got.update({'count':len(st['cards']),'newIds':newids,'states':[(e['id'],e['st']) for e in s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(e=>({id:e.getAttribute('data-card-id'),st:e.getAttribute('data-card-state')}))")],'saved':len(s.state.saved),'reasons':[w['body'].get('reason') for w in s.state.saved],'active':s.page.evaluate("() => ({tag:document.activeElement.tagName,im:document.activeElement.getAttribute('data-im'),ce:document.activeElement.getAttribute('contenteditable'),cls:(document.activeElement.getAttribute('class')||'').slice(0,60)})")})
            else: got['outside']=True
            s.shot(out/(a.tag+'-r1-'+spec+'-dblclick.png')); rows.append(got); print(a.tag,'dbl',spec,json.dumps({k:got.get(k) for k in ['measuredScale','count','newIds','states','saved','reasons']},ensure_ascii=False),flush=True)
        (out/(a.tag+'-r1-probe-matrix.json')).write_text(json.dumps(rows,ensure_ascii=False,indent=2,default=str),encoding='utf8')
if __name__=='__main__': main()