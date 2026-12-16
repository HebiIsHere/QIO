# -*- coding: utf-8 -*-
"""Agent F deterministic independent world datasets (no production fixture reuse). Raw state goes to real backend."""
import math, copy, hashlib, json
STAMP="2026-12-17T00:00:00.000Z"
W,H=240,150
COL,ROW=264,168
FENCE=chr(96)*3

def _card(i,x,y,kind="text",content=None,meta=None,w=W,h=H,**extra):
    c={"id":"f%05d"%i,"kind":kind,"content":("合成卡 %05d / 3B independent fixture"%i if content is None else content),"meta":meta or {"name":"合成卡 %05d"%i},"x":float(x),"y":float(y),"w":w,"h":h,"checked":True,"hidden":False,"participation":"included","version":1,"folded":False,"bookmarked":False,"deleted":False,"createdAt":STAMP,"updatedAt":STAMP}
    c.update(extra); return c

def _group(g,members,x,y,w=1.0,h=1.0,name=None):
    return {"id":"fg%04d"%g,"name":name or ("合成组 %04d"%g),"defaultName":False,"ordered":False,"x":float(x),"y":float(y),"w":float(w),"h":float(h),"members":list(members),"collapsed":False,"deleted":False,"createdAt":STAMP,"updatedAt":STAMP,"version":1}

def _link(i,s,d,meaning=None):
    return {"id":"fl%05d"%i,"src":s,"dst":d,"direction":False,"meaning":meaning or ("合成关系 %05d"%i),"curve":{"x":0,"y":0},"deleted":False,"createdAt":STAMP,"updatedAt":STAMP,"version":1}

def mixed_card(i,x,y,slot='short',attachment=None):
    """Kind patterns cover all three text sizes, Markdown tables/quotes/folded heading, old-style code/url, missing file, image."""
    if slot=='short': return _card(i,x,y,content=("短文字卡 %05d"%i))
    if slot=='long': return _card(i,x,y,content=("长正文观察与结论 %05d："%i)+"分段说明：结果、限制、方法、来源。\n第二段：继续核对。\n"*16)
    if slot=='markdown':
        md=("# 结果复核 %05d\n\n"%i)+"## 数据表\n\n| 项目 | 结果 |\n| --- | --- |\n| 样本 | 12 |\n| 状态 | 已记录 |\n\n> 引用说明：保留原始证据。\n\n- 第一项\n- 第二项\n\n"+FENCE+"python\nfor i in range(3):\n    print(i)\n"+FENCE
        return _card(i,x,y,kind="reply",content=md,meta={"name":"结果卡 %05d"%i,"title":"复核 %05d"%i})
    if slot=='code': return _card(i,x,y,kind="code",content=("export const measure_%05d = (x: number) => x * 2; // legacy code fixture"%i),meta={"name":"sample-%05d.ts"%(i%10000),"language":"typescript"})
    if slot=='url': return _card(i,x,y,kind="url",content="https://example.invalid/reference/%05d"%i,meta={"name":"本地参考链接 %05d"%i,"title":"参考链接 %05d"%i,"href":"https://example.invalid/reference/%05d"%i})
    if slot=='image': return _card(i,x,y,kind="file",content="",meta={"name":attachment["name"],"file":attachment,"version":1})
    if slot=='file': return _card(i,x,y,kind="file",content="",meta={"name":attachment["name"],"file":attachment,"version":1})
    if slot=='missing': return _card(i,x,y,kind="file",content="",meta={"name":"缺失附件-%05d.pdf"%i,"file":{"attachmentId":"missing-att-%05d"%i,"name":"缺失附件-%05d.pdf"%i,"size":4096,"version":1},"version":1})
    if slot=='folded': return _card(i,x,y,kind="text",folded=True,content="折叠标题卡 %05d；只留真实标题行，正文仍保存在业务数据中。"%i)
    raise ValueError(slot)

def make_fixedvisible(total, visible=20, attachments=None, group_count=0, link_count=0, mixed=False, seed=39):
    """20 in-view on original 4x5 grid (240x150, step264/168), rest start y>=1400. Mixed optional every slot."""
    cards=[]; groups=[]
    if group_count:
        # 4 ungrouped + group_count clusters of 4 cards; first cluster + loose 4 visible.
        loose=4
        for i in range(loose): cards.append(_card(i+1,80+(i%2)*COL,120+(i//2)*ROW))
        cards+=[]; idx=loose
        cols=max(1,int(math.ceil(math.sqrt(group_count))))
        for g in range(group_count):
            gx= 900+(g%cols)*620; gy=120+(g//cols)*470
            mem=[]
            for m in range(4):
                ci=idx+1; c=_card(ci,gx+(m%2)*COL,gy+(m//2)*ROW); cards.append(c); mem.append(c["id"]); idx+=1
            groups.append(_group(g+1,mem,gx,gy))
        rest=total-len(cards)
        for k in range(rest):
            cards.append(_card(idx+1,80+(k%18)*COL,2500+(k//18)*ROW)); idx+=1
    else:
        for k in range(total):
            i=k+1
            if k<visible:
                x=80+(k%5)*COL; y=100+(k//5)*160
            else:
                q=k-visible; x=80+(q%24)*COL; y=1400+(q//24)*ROW
            cards.append(_card(i,x,y))
    if mixed:
        slots=('short','long','markdown','code','image','file','url','missing')
        atts=attachments or {"images":[]}
        for j,c in enumerate(cards):
            s=slots[j%len(slots)]
            if s=='image':
                im=atts.get("images",[])
                if not im: s='short'
                else: s='image' if im[j%len(im)].get("ok",True) else 'missing'
            if s=='file':
                fs=atts.get("files",[])
                if not fs: s='short'
                else:
                    f=fs[(j//len(slots))%len(fs)]
                    if not f.get("ok",True): s='missing'
                    else: c.update(mixed_card(int(c["id"][1:]),c["x"],c["y"],'file',f)); continue
            if s=='image':
                im=atts["images"][j%len(atts["images"])]
                c.update(mixed_card(int(c["id"][1:]),c["x"],c["y"],'image',im)); continue
            if s=='missing': c.update(mixed_card(int(c["id"][1:]),c["x"],c["y"],'missing')); continue
            c.update(mixed_card(int(c["id"][1:]),c["x"],c["y"],s))
            if j%11==0 and c.get("kind") in ("text","reply"): c["folded"]=True
        # Ensure all kinds even beyond one pass. Could add small cells inside viewport? caller asserts distribution.
    # Links always unique id / deterministic; reject self edges (true relations, never fake orphan placeholders).
    links=[]
    if link_count:
        n=len(cards)
        i=0
        while len(links)<link_count:
            a=cards[(i*7+1)%n]["id"]; b=cards[(i*13+3)%n]["id"]; i+=1
            if a==b or any((l["src"],l["dst"])==(a,b) for l in links[-30:]): continue
            links.append(_link(len(links)+1,a,b))
    cards.sort(key=lambda c:c["id"]); groups.sort(key=lambda g:g["id"])
    return {"name":"f-fixedvisible-%d"%total,"cards":cards,"groups":groups,"links":links,"initialView":{"x":0,"y":0,"scale":1},"expectedDataCounts":{"cards":len(cards),"groups":len(groups),"links":len(links)}}

def make_density(total=1000,cols=40):
    """Continuous 40-col grid; with board viewport 1600x900 gives 12/20/56/90/255/1000 at scales 1.8/1.4/.75/.6/.36/.14."""
    cards=[_card(i+1,80+(i%cols)*COL,100+(i//cols)*160) for i in range(total)]
    return {"name":"f-density-%d"%total,"cards":cards,"groups":[],"links":[],"initialView":{"x":0,"y":0,"scale":1},"expectedDataCounts":{"cards":len(cards),"groups":0,"links":0}}

def state_payload(ds,board_id,seq):
    return {"boardId":board_id,"seq":int(seq),"updatedAt":STAMP,"cards":copy.deepcopy(ds["cards"]),"groups":copy.deepcopy(ds["groups"]),"links":copy.deepcopy(ds["links"]),"selection":[],"participationVersion":1}

def semantic_digest(state):
    """Order-and-bytes of business state explicitly ignoring updatedAt/seq save envelope; preserved render fields included."""
    cards=[]
    keys=("id","kind","content","meta","x","y","w","h","checked","hidden","participation","folded","bookmarked","deleted")
    for c in state.get("cards",[]): cards.append({k:c.get(k) for k in keys})
    gs=[{k:g.get(k) for k in ("id","name","defaultName","ordered","x","y","w","h","members","collapsed","deleted")} for g in state.get("groups",[])]
    ls=[{k:l.get(k) for k in ("id","src","dst","direction","meaning","curve","deleted")} for l in state.get("links",[])]
    normalized={"cards":cards,"groups":gs,"links":ls,"selection":state.get("selection",[]),"participationVersion":state.get("participationVersion")}
    raw=json.dumps(normalized,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode("utf-8")
    return {"semanticSha256":hashlib.sha256(raw).hexdigest(),"counts":{"cards":len(cards),"groups":len(gs),"links":len(ls)},"bytes":len(raw)}

def kind_histogram(ds):
    h={}; slots={}
    for c in ds["cards"]:
        key=(c.get("kind") or "text")+(":folded" if c.get("folded") else "")
        h[key]=h.get(key,0)+1
    return h

if __name__=="__main__":
    print(kind_histogram(make_fixedvisible(100)))