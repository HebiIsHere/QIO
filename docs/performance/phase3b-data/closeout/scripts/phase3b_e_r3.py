from __future__ import annotations
import sys, json, argparse, copy, re, hashlib, struct, zlib
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *

def dom_titles(s):
    return s.page.evaluate("""() => [...document.querySelectorAll('article[data-im=\"card\"]')].map(c => { const t=c.querySelector('[data-im=\"card-title\"]'); if(!t) return null; const r=t.getBoundingClientRect(); const cs=getComputedStyle(t); return {id:c.getAttribute('data-card-id'), text:t.textContent, x:r.x,y:r.y,w:r.width,h:r.height, scrollWidth:t.scrollWidth, clientWidth:t.clientWidth, overflow:cs.overflow, textOverflow:cs.textOverflow, whiteSpace:cs.whiteSpace, state:c.getAttribute('data-card-state')}; }).filter(Boolean)""")
def run_fixture(s, fixture):
    s.state.state=copy.deepcopy(fixture); s.state.saved.clear(); s.state.posts.clear(); s.state.requests.clear()
    s.page.reload(wait_until='domcontentloaded', timeout=30000); s.page.wait_for_function("() => !!document.querySelector('.board-viewport')", timeout=15000); s.page.wait_for_timeout(1100)
def lite_titles(s):
    return s.page.evaluate("""() => { const out={}; const c=document.querySelector('canvas[data-im=\"board-lite-canvas\"]'); if(!c) return {noCanvas:true}; const ctx=c.getContext('2d'); const w=c.width,h=c.height; let d; try{d=ctx.getImageData(0,0,w,h).data;}catch(e){return {err:String(e)};} return {w,h,dpr:devicePixelRatio}; }""")

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='S'); ap.add_argument('--scales',default='1.5,1.0,0.75,0.6,0.55,0.5,0.45,0.44,0.4,0.35,0.3,0.25,0.2,0.15,0.1,viewall'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    pw_ctx=sync_playwright(); pw=pw_ctx.start()
    fx=fixture_probe(); res={'titles':{},'frames':[]}; rows=[]
    wide=fixture_probe(); wide['cards'].append(card(20,'text','远处置于视图外的卡片，用于把“查看全部”的适配比例压到很低。',x=5200,y=2500,w=260,h=160))
    # Build a visual fixture with all required card types visible at 100%
    md_all = "# 验收主标题\n\n普通段落：用于检查标题、正文、加粗与布局。\n\n## 二级标题\n\n- 列表项甲\n- 列表项乙\n\n> 引用一句话：信息必须完整。\n\n```python\ndef greet(name):\n    return f\"hello {name}\"\n```\n\n[示例链接](https://example.com/e)"
    vis=copy.deepcopy(fx)
    vis['cards']=[
      card(100,'text','普通文字卡：没有显式标题，直接显示正文内容，用于连续缩放观察。',x=40,y=40,w=260,h=160),
      card(101,'text','# 含标题文字卡\n\n这是含标题文字卡的正文，用于检查标题层级与裁剪。',x=330,y=40,w=300,h=170),
      card(102,'text','长正文：'+('这是一段很长的正文内容，用于检查阅读态与正文滚动。'*10),x=660,y=40,w=320,h=190),
      card(103,'code','function greet(name) {\n  return `hello ${name}`;\n}\nconsole.log(greet("qio"));',x=1010,y=40,w=250,h=170),
      card(104,'text',md_all.replace('# 验收主标题','# 列表与引用').split('```')[0] + '- 列表项甲\n- 列表项乙\n\n> 引用一句话：信息必须完整。',x=40,y=240,w=300,h=210),
      card(105,'reply',md_all,x=370,y=240,w=330,h=260),
      card(106,'file','',x=730,y=250,w=300,h=190,name='已关联图片卡-验收_图片完整文件名.png',file={'name':'已关联图片卡-验收_图片完整文件名.png','attachmentId':'att-e-img','size':3800}),
      card(107,'file','',x=1040,y=230,w=200,h=190,name='未关联文件卡-长文件名用于检查.txt',file={'name':'未关联文件卡-长文件名用于检查.txt','attachmentId':'att-e-none','size':1200}),
      card(108,'file','',x=30,y=500,w=300,h=170,name='缺失文件卡-本地文件已经不存在.pdf',file={'name':'缺失文件卡-本地文件已经不存在.pdf','attachmentId':'att-e-missing','size':2200,'missing':True}),
      card(109,'text','折叠卡片的标题行正文——应只显示折叠行。',x=360,y=530,w=260,h=140,folded=True),
      card(110,'text','已选中的卡片正文：检查 accent 高亮与边框。',x=650,y=530,w=260,h=150),
      card(111,'text','有序组内第一张。',x=960,y=520,w=200,h=120),
      card(112,'text','有序组内第二张。',x=960,y=660,w=200,h=120),
    ]
    # add all type summary cards in view: plain, titled, long, code, list, quote, markdown reply, image, unassociated file, missing, folded, selected, group, links
    vis['groups']=[{'id':'vg1','name':'验收有序组','defaultName':False,'ordered':True,'x':930,'y':460,'w':260,'h':360,'members':['c0112','c0113'],'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1}]
    vis['links']=[{'id':'vl1','src':'c0102','dst':'c0108','direction':True,'meaning':'验收关系连接','deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1},{'id':'vl2','src':'c0103','dst':'c0112','direction':False,'meaning':'复杂曲线关系','curve':{'x':120,'y':230},'deleted':False,'createdAt':STAMP,'updatedAt':STAMP,'version':1}]
    vis['selection']=['c0111']; vis['boardId']=BOARD_ID
    def open_with(fixture, view):
        return Session(pw, Path(a.dist), copy.deepcopy(fixture), viewport=(1280,800), dpr=1.0, saved_view=view, settle_ms=2400)
    # title DOM at several scales
    for spec in ['1.0','0.6','0.55','0.5','0.44','0.4','0.3','0.25']:
        with open_with(fx, {'x':0,'y':0,'scale':float(spec)}) as s:
            s.page.wait_for_timeout(500); tt=dom_titles(s); res['titles'][spec]=tt; lite=lite_titles(s)
            print(a.tag,'R3 titles@'+spec,'scale',round(s.view()['scale'],4),'domTitles',len(tt),'liteCanvas',bool(lite.get('dpr')),'domIds',s.snap()['domIds'],flush=True); s.shot(out/(a.tag+'-r3-title-'+spec+'.png'))
    # visual frame suite: fresh session per scale
    for spec in a.scales.split(','):
        target=1.0 if spec=='viewall' else float(spec)
        init_fixture = wide if spec=='viewall' else vis
        with open_with(init_fixture, {'x':0,'y':0,'scale':target}) as s:
            if spec=='viewall':
                s.page.locator('[data-im="view-all"]').first.click(timeout=4000); s.page.wait_for_timeout(1200)
            s.page.wait_for_timeout(650)
            v=s.view(); snap=s.snap(); name=spec.replace('.','p')
            shot=str(out/(a.tag+'-vis-'+name+'.png')); s.shot(shot)
            row={'spec':spec,'measuredScale':round(v['scale'],5),'view':v,'domIds':snap['domIds'],'lite':snap.get('litePixels'),'titles':snap.get('titles'),'groups':list((snap.get('groups') or {}).keys()),'links':[l['id'] for l in snap.get('links',[])],'shot':shot,'errors':s.errors[-3:]}
            rows.append(row); print(a.tag,'R3 vis',spec,json.dumps({'scale':round(v['scale'],4),'dom':len(snap['domIds']),'liteNonzero':(snap.get('litePixels') or {}).get('nonzero',0),'titlesShown':list((snap.get('titles') or {}).keys()),'groups':list((snap.get('groups') or {}).keys()),'links':[l['id'] for l in snap.get('links',[])]},ensure_ascii=False),flush=True)
            if spec=='1.0':
                info=s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card]')].map(c => { const r=c.getBoundingClientRect(); const t=c.querySelector('[data-im=card-title]'); const img=c.querySelector('img'); return {id:c.getAttribute('data-card-id'), state:c.getAttribute('data-card-state'), rect:[r.x,r.y,r.width,r.height], title:t?t.textContent:null, titleBox:t?[t.getBoundingClientRect().width,t.scrollWidth,t.clientWidth]:null, img:img?{complete:img.complete,nw:img.naturalWidth,nh:img.naturalHeight,rect:(()=>{const x=img.getBoundingClientRect();return [x.x,x.y,x.width,x.height];})()}:null, text:(c.innerText||'').slice(0,140)}; })")
                res['cards100']=info; res['errors']=s.errors[:10]
    res['frames']=rows
    (out/(a.tag+'-r3-results.json')).write_text(json.dumps(res,ensure_ascii=False,indent=1,default=str),encoding='utf8')
    # sessions closed their own browsers; nothing else to stop
    print('R3 DONE',a.tag,'frames',len(rows),'errors',len(res.get('errors',[])))
if __name__=='__main__': main()