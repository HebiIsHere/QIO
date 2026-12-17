"""Agent E R1 supplementary operations matrix (T full; B/S optional): real mouse/keyboard at 100/40/25/viewall.
Operations: ctrl add/cancel, shift multi, group card drag, file click, folded click, toolbar open, resize, connect link,
blank click deselect, blank dblclick add, space marquee, middle pan, Escape cancel. Fresh browser context per case."""
from __future__ import annotations
import sys, json, argparse, copy, math, time
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

def sel_dom(s):
    return s.page.evaluate("() => [...document.querySelectorAll('article[data-im=\"card\"]')].filter(e=>e.classList.contains('selected')).map(e=>e.getAttribute('data-card-id'))")
def card_pt(s, fx, cid, off=(0.5,0.5)):
    snap=s.snap(); v=s.view(); vp=snap['vp']; c=next(x for x in fx['cards'] if x['id']==cid)
    return [vp['x']+c['x']*v['scale']+v['x']+c['w']*v['scale']*off[0], vp['y']+c['y']*v['scale']+v['y']+c['h']*v['scale']*off[1]]
def blank_pt(s, fx, prefer=(1150,600)):
    snap=s.snap(); v=s.view(); vp=snap['vp']; pts=[prefer,(1150,620),(1180,560),(60,700),(1200,700),(640,720)]
    for p in pts:
        if not (vp['x']+5<=p[0]<=vp['x']+vp['w']-5 and vp['y']+5<=p[1]<=vp['y']+vp['h']-5): continue
        wx=(p[0]-vp['x']-v['x'])/v['scale']; wy=(p[1]-vp['y']-v['y'])/v['scale']
        hit=False
        for c in fx['cards']:
            if c.get('deleted'): continue
            if c['x']<=wx<=c['x']+c['w'] and c['y']<=wy<=c['y']+c['h']: hit=True; break
        if not hit: return p
    return prefer
def base_fixture():
    fx=fixture_probe()
    fx['groups']=[{'id':'g1','name':'验收分组','defaultName':False,'ordered':False,'x':30,'y':30,'w':300,'h':210,'members':['c0001'],'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1}]
    return fx

def run_case(pw, dist, spec, op, out, tag):
    fx=base_fixture(); target=1.0 if spec=='viewall' else float(spec)/100.0
    wide=copy.deepcopy(fx); wide['cards'].append(card(20,'text','远处置于视图外的卡片，用于把“查看全部”的适配比例压到很低。',x=5200,y=2500,w=260,h=160))
    fixture = wide if spec=='viewall' else fx
    with Session(pw, Path(dist), copy.deepcopy(fixture), viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':target}, settle_ms=2400) as s:
        if spec=='viewall':
            s.page.locator('[data-im="view-all"]').first.click(timeout=4000); s.page.wait_for_timeout(1100)
        s.page.wait_for_timeout(500); v0=s.view(); snap0=s.snap(); vp=snap0['vp']; base_saved=len(s.state.saved); base_cards=len(s.state.state['cards']); base_links=len(s.state.state.get('links',[]))
        r={'op':op,'scale':spec,'measuredScale':round(v0['scale'],5),'viewBefore':v0,'domBefore':snap0['domIds'],'baseSaved':base_saved}
        p=s.page
        if op=='ctrl_add_cancel':
            p.mouse.click(*card_pt(s,fx,'c0001')); p.wait_for_timeout(450); a=sel_dom(s)
            p.keyboard.down('Control'); p.mouse.click(*card_pt(s,fx,'c0003')); p.keyboard.up('Control'); p.wait_for_timeout(500); b=sel_dom(s)
            p.keyboard.down('Control'); p.mouse.click(*card_pt(s,fx,'c0001')); p.keyboard.up('Control'); p.wait_for_timeout(500); c=sel_dom(s)
            r.update({'afterClick':a,'afterCtrlAdd':b,'afterCtrlCancel':c,'ok':('c0001' in a and 'c0003' in b and 'c0001' not in c and 'c0003' in c)})
        elif op=='shift_multi':
            p.mouse.click(*card_pt(s,fx,'c0001')); p.wait_for_timeout(450)
            p.keyboard.down('Shift'); p.mouse.click(*card_pt(s,fx,'c0003')); p.keyboard.up('Shift'); p.wait_for_timeout(550); b=sel_dom(s)
            r.update({'afterShift':b,'ok':('c0001' in b and 'c0003' in b)})
        elif op=='group_card_drag':
            pt=card_pt(s,fx,'c0001'); ddx=100*v0['scale']; ddy=60*v0['scale']; p.mouse.move(*pt); p.mouse.down(); p.wait_for_timeout(70)
            for i in range(1,10): p.mouse.move(pt[0]+ddx*i/9,pt[1]+ddy*i/9); p.wait_for_timeout(30)
            p.mouse.up(); p.wait_for_timeout(1300); st=s.state.state; c1=next(x for x in st['cards'] if x['id']=='c0001'); g=next((x for x in st.get('groups',[]) if x['id']=='g1'),None)
            r.update({'c1':{k:c1[k] for k in ['x','y','w','h']},'group':{k:g[k] for k in ['x','y','w','h','members']} if g else None,'viewAfter':s.view(),'saved':len(s.state.saved)-base_saved,'reasons':[w['body'].get('reason') for w in s.state.saved[base_saved:]],'ok':(abs(c1['x']-160)<=3 and abs(c1['y']-120)<=3 and abs(s.view()['x']-v0['x'])<1)})
        elif op=='file_click':
            p.mouse.click(*card_pt(s,fx,'c0004')); p.wait_for_timeout(700); r.update({'selected':sel_dom(s),'ok':('c0004' in sel_dom(s))})
        elif op=='folded_click':
            p.mouse.click(*card_pt(s,fx,'c0006')); p.wait_for_timeout(700); r.update({'selected':sel_dom(s),'ok':('c0006' in sel_dom(s))})
        elif op=='toolbar_open':
            p.mouse.click(*card_pt(s,fx,'c0001')); p.wait_for_timeout(800); tb=p.evaluate("() => { const h=document.querySelector('[data-im=\"card-toolbar-host\"]'); return h?{owner:h.getAttribute('data-owner-card-id'),visible:h.getAttribute('data-toolbar-visible'),buttons:h.querySelectorAll('button').length}:null; }")
            r.update({'toolbar':tb,'ok':bool(tb and tb.get('owner')=='c0001' and tb.get('visible')=='1')})
        elif op=='resize':
            p.mouse.click(*card_pt(s,fx,'c0001')); p.wait_for_timeout(800); hb=p.evaluate("() => { const e=document.querySelector('[data-im=\"corner-resize\"][data-card-id=\"c0001\"]'); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height}; }")
            if hb:
                st=[hb['x']+hb['w']-8, hb['y']+hb['h']-8]; p.mouse.move(*st); p.mouse.down(); p.wait_for_timeout(70)
                for i in range(1,8): p.mouse.move(st[0]+60*i/7, st[1]+40*i/7); p.wait_for_timeout(30)
                p.mouse.up(); p.wait_for_timeout(1300); c1=next(x for x in s.state.state['cards'] if x['id']=='c0001'); r.update({'handle':hb,'c1':{k:c1[k] for k in ['x','y','w','h']},'saved':len(s.state.saved)-base_saved,'reasons':[w['body'].get('reason') for w in s.state.saved[base_saved:]],'ok':(c1['w']>260+10 and c1['h']>160+5)})
            else: r.update({'handle':None,'ok':False,'note':'no corner-resize handle'})
        elif op=='connect_link':
            p.mouse.click(*card_pt(s,fx,'c0001')); p.wait_for_timeout(800); cp=p.evaluate("() => { const e=document.querySelector('[data-im=\"connect-point\"][data-card-id=\"c0001\"][data-side=\"right\"]'); if(!e) return null; const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; }")
            if cp:
                tgt=card_pt(s,fx,'c0003'); p.mouse.move(cp['x'],cp['y']); p.mouse.down(); p.wait_for_timeout(80)
                for i in range(1,10): p.mouse.move(cp['x']+(tgt[0]-cp['x'])*i/9, cp['y']+(tgt[1]-cp['y'])*i/9); p.wait_for_timeout(35)
                p.mouse.up(); p.wait_for_timeout(1300); links=s.state.state.get('links',[]); r.update({'connectPoint':cp,'links':[(l.get('src'),l.get('dst')) for l in links],'saved':len(s.state.saved)-base_saved,'reasons':[w['body'].get('reason') for w in s.state.saved[base_saved:]],'ok':(len(links)>base_links)})
            else: r.update({'connectPoint':None,'ok':False,'note':'no connect point'})
        elif op=='blank_click_deselect':
            p.mouse.click(*card_pt(s,fx,'c0001')); p.wait_for_timeout(600); a=sel_dom(s); bp=blank_pt(s,fx); p.mouse.click(*bp); p.wait_for_timeout(800); b=sel_dom(s)
            r.update({'afterSelect':a,'blank':bp,'afterBlank':b,'ok':('c0001' in a and len(b)==0)})
        elif op=='blank_dblclick_add':
            bp=blank_pt(s,fx); p.mouse.dblclick(*bp); p.wait_for_timeout(1500); st=s.state.state; newids=[x['id'] for x in st['cards'] if x['id'] not in [y['id'] for y in fx['cards']]]
            r.update({'blank':bp,'countBefore':base_cards,'countAfter':len(st['cards']),'newIds':newids,'saved':len(s.state.saved)-base_saved,'reasons':[w['body'].get('reason') for w in s.state.saved[base_saved:]],'ok':(len(st['cards'])==base_cards+1 and len(newids)==1)})
        elif op=='space_marquee':
            p.keyboard.down('Space'); p.wait_for_timeout(80); st=[vp['x']+4, vp['y']+4]; en=[vp['x']+min(vp['w']-8, 900*v0['scale']+80), vp['y']+min(vp['h']-8, 360*v0['scale']+80)]
            p.mouse.move(*st); p.mouse.down(); p.wait_for_timeout(70)
            for i in range(1,9): p.mouse.move(st[0]+(en[0]-st[0])*i/8, st[1]+(en[1]-st[1])*i/8); p.wait_for_timeout(30)
            p.mouse.up(); p.keyboard.up('Space'); p.wait_for_timeout(900); sel=sel_dom(s); r.update({'start':st,'end':en,'selected':sel,'saved':len(s.state.saved)-base_saved,'reasons':[w['body'].get('reason') for w in s.state.saved[base_saved:]],'ok':('c0001' in sel)})
        elif op=='middle_pan':
            bp=blank_pt(s,fx); p.mouse.move(*bp); p.mouse.down(button='middle'); p.wait_for_timeout(70)
            for i in range(1,8): p.mouse.move(bp[0]+100*i/7, bp[1]+50*i/7); p.wait_for_timeout(30)
            p.mouse.up(button='middle'); p.wait_for_timeout(500); v1=s.view(); r.update({'viewAfter':v1,'saved':len(s.state.saved)-base_saved,'ok':(abs(v1['x']-v0['x']-100)<2 and abs(v1['y']-v0['y']-50)<2 and len(s.state.saved)==base_saved)})
        elif op=='escape_cancel':
            pt=card_pt(s,fx,'c0001'); ddx=100*v0['scale']; ddy=60*v0['scale']; p.mouse.move(*pt); p.mouse.down(); p.wait_for_timeout(70)
            for i in range(1,6): p.mouse.move(pt[0]+ddx*i/6,pt[1]+ddy*i/6); p.wait_for_timeout(35)
            p.keyboard.press('Escape'); p.wait_for_timeout(150); p.mouse.up(); p.wait_for_timeout(1000); c1=next(x for x in s.state.state['cards'] if x['id']=='c0001'); v1=s.view()
            r.update({'c1':{k:c1[k] for k in ['x','y','w','h']},'viewAfter':v1,'saved':len(s.state.saved)-base_saved,'ok':(abs(c1['x']-60)<1 and abs(c1['y']-60)<1 and abs(v1['x']-v0['x'])<1 and len(s.state.saved)==base_saved)})
        r['errors']=s.errors[:3]; return r

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='T'); ap.add_argument('--scales',default='100,40,25,viewall'); ap.add_argument('--ops',default='ctrl_add_cancel,shift_multi,group_card_drag,file_click,folded_click,toolbar_open,resize,connect_link,blank_click_deselect,blank_dblclick_add,space_marquee,middle_pan,escape_cancel'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); rows=[]
    with sync_playwright() as pw:
      for spec in a.scales.split(','):
        for op in a.ops.split(','):
            try:
                r=run_case(pw,a.dist,spec,op,out,a.tag)
            except Exception as ex:
                r={'op':op,'scale':spec,'ok':False,'exception':str(ex)[:300]}
            rows.append(r); print(a.tag,'ops',spec,op,'OK' if r.get('ok') else 'FAIL',json.dumps({k:r.get(k) for k in ['selected','afterCtrlAdd','afterCtrlCancel','afterShift','c1','toolbar','links','countAfter','newIds','viewAfter','saved','reasons','exception','note'] if r.get(k) is not None},ensure_ascii=False)[:400],flush=True)
            (out/(a.tag+'-r1-ops-results.json')).write_text(json.dumps(rows,ensure_ascii=False,indent=1,default=str),encoding='utf8')
    print('OPS SUMMARY',a.tag,'total',len(rows),'ok',sum(1 for r in rows if r.get('ok')),'fail',[(r['scale'],r['op']) for r in rows if not r.get('ok')])
if __name__=='__main__': main()