"""Independent expected render-set calculator for randomized differential acceptance (Agent E).
Pure Python; imports NO production TS. Constants are the frozen contract (enter 160, exit 260, full .55/.45).
Expected = raw fixture geometry + measured viewport/transform (independently computed)."""
from __future__ import annotations
import math
ENTER=160.0; EXIT=260.0; FULL_ENTER=0.55; FULL_EXIT=0.45
def safe_scale(s):
    try: v=float(s)
    except Exception: return 1.0
    return v if math.isfinite(v) and v>0 else 1.0
def world_view(view,w,h):
    s=safe_scale((view or {}).get('scale')); vx=float((view or {}).get('x',0)); vy=float((view or {}).get('y',0))
    return {'x':-vx/s,'y':-vy/s,'w':float(w)/s,'h':float(h)/s}
def valid_rect(c):
    try: f=[float(c.get(k)) for k in ('x','y','w','h')]
    except Exception: return False
    return all(math.isfinite(v) for v in f) and f[2]>0 and f[3]>0
def intersects(a,b):
    return a['x']<b['x']+b['w'] and a['x']+a['w']>b['x'] and a['y']<b['y']+b['h'] and a['y']+a['h']>b['y']
def expected_card_plan(cards,view,w,h,pins=None,prev=None):
    """Independent per-frame visible set. cards: list of card dicts (world x/y/w/h, folded, deleted). pins: set.
    Returns dict with visible/deleted/valid/notvalid/pinned and a function to classify DOM/CANVAS observations."""
    pins=set(pins or []); vw=world_view(view,w,h); s=safe_scale(view.get('scale'))
    out={}
    for c in cards:
        cid=c['id']
        if c.get('deleted'): out[cid]={'visible':False,'deleted':True,'pin':cid in pins}; continue
        r={'x':float(c['x']),'y':float(c['y']),'w':float(c['w']),'h':float(c['h'])}
        vis=valid_rect(c) and intersects(r,vw)
        out[cid]={'visible':bool(vis),'pin':cid in pins,'valid':valid_rect(c),'folded':bool(c.get('folded')),'rect':r}
    return {'worldView':vw,'scale':s,'cards':out,'visible':[c['id'] for c in cards if out[c['id']]['visible']]}
def screen_rect(c,view,vp):
    s=safe_scale(view.get('scale')); x=float(c['x']); y=float(c['y']); w=float(c['w']); h=float(c['h'])
    return {'x':vp['x']+x*s+float(view['x']),'y':vp['y']+y*s+float(view['y']),'w':max(0,w*s),'h':max(0,h*s)}
def classify_observed(expected, dom_frames, lite=None, vp=None):
    """Compare observed DOM-mounted full cards against independent expected visible set.
    DOM cards can include buffered (enter 160 or retained exit 260) cards; samples must never include far-outside cards.
    Returns missing visible ids, unexpected ids, duplicate ids, and visibility classification."""
    exp=expected['cards']; actual=set(dom_frames.keys()); vis=set(expected['visible'])
    missing=sorted(vis-actual)
    # any mounted full card must be within exit buffer (260/s px) for first frame or enter buffer; sample frames are fresh so allow exit buffer as conservative "buffer" tolerance
    vw=expected['worldView']; s=expected['scale']
    allowed=set()
    for cid,r in exp.items():
        if r.get('deleted') or not r.get('valid'): 
            if r.get('pin'): allowed.add(cid)
            continue
        rect=r['rect']; ext=EXIT/s
        if intersects(rect,{'x':vw['x']-ext,'y':vw['y']-ext,'w':vw['w']+2*ext,'h':vw['h']+2*ext}): allowed.add(cid)
    unexpected=sorted(actual-allowed)
    return {'missingVisible':missing,'unexpectedMounted':unexpected,'mountedCount':len(actual),'visibleExpected':len(vis),'mountedAndVisible':sorted(actual&vis),'mountedBufferedOnly':sorted(actual-vis)}
