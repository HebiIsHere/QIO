from __future__ import annotations
import sys, json, argparse, copy
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *
OBS = r"""
(() => {
  if (window.__eCanvas) return;
  const recs = []; window.__eCanvas = {records: recs};
  const orig = CanvasRenderingContext2D.prototype;
  const d = Object.getOwnPropertyDescriptor(orig, 'fillText');
  if (d && typeof d.value === 'function') {
    const fn = d.value;
    Object.defineProperty(orig, 'fillText', { configurable:true, value: function(text, x, y, maxWidth) {
      let m=null; try { const t=this.getTransform(); m={a:t.a,b:t.b,c:t.c,d:t.d,e:t.e,f:t.f}; } catch(e) {}
      recs.push({text:String(text), x:Number(x), y:Number(y), maxWidth: maxWidth===undefined?null:Number(maxWidth), alpha:this.globalAlpha, font:this.font, transform:m, canvas:this.canvas?this.canvas.getAttribute('data-im'):null});
      return fn.apply(this, arguments);
    } });
  }
})();
"""
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True); ap.add_argument('--tag',default='T'); a=ap.parse_args()
    out=Path(a.out); out.mkdir(parents=True,exist_ok=True); fx=fixture_probe(); res={}
    with sync_playwright() as pw:
      for spec in ['0.4','0.25']:
        with Session(pw, Path(a.dist), copy.deepcopy(fx), viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':float(spec)}, settle_ms=2200, extra_init=OBS) as s:
            s.page.wait_for_timeout(900); snap=s.snap(); recs=s.page.evaluate('() => window.__eCanvas ? window.__eCanvas.records.slice() : []')
            texts=[r for r in recs if r.get('canvas')=='board-lite-canvas' and r.get('text')]
            title_hits=[r for r in texts if any(k in r['text'] for k in ['年度','2026','验收','报告','附件','文件名','QIO'])]
            dom_titles=s.page.evaluate("() => [...document.querySelectorAll('article[data-im=card] [data-im=card-title]')].map(t=>({text:t.textContent, scrollWidth:t.scrollWidth, clientWidth:t.clientWidth, overflow:getComputedStyle(t).overflow, textOverflow:getComputedStyle(t).textOverflow}))")
            row={'spec':spec,'scale':round(s.view()['scale'],4),'domIds':snap['domIds'],'litePixels':snap.get('litePixels'),'domTitles':dom_titles,'fillTextCount':len(texts),'titleHits':title_hits[:12],'allTextsSample':[r['text'][:60] for r in texts[:25]],'errors':s.errors[:3]}
            res[spec]=row; print(a.tag,'title',spec,json.dumps({'scale':row['scale'],'domIds':len(row['domIds']),'domTitles':len(dom_titles),'fillTextCount':len(texts),'titleHits':[(r['text'][:30],r['alpha'],r['maxWidth']) for r in title_hits[:6]],'sample':row['allTextsSample'][:8]},ensure_ascii=False),flush=True); s.shot(out/(a.tag+'-titleprobe-'+spec+'.png'))
    (out/(a.tag+'-titleprobe.json')).write_text(json.dumps(res,ensure_ascii=False,indent=1,default=str),encoding='utf8')
if __name__=='__main__': main()