from __future__ import annotations
import sys, json, argparse, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from phase3b_e_harness import *
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dist',required=True); ap.add_argument('--out',required=True)
    a=ap.parse_args(); out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
      with Session(pw, Path(a.dist), fixture_probe(), viewport=(1280,800), dpr=1.0, saved_view={'x':0,'y':0,'scale':1}) as s:
        s.page.wait_for_timeout(1200)
        print('errs', s.errors[:4]); print('saved at start', len(s.state.saved), [x['path'] for x in s.state.saved])
        info=s.page.evaluate("""() => {
          const c = document.querySelector('article[data-card-id=\"c0002\"]');
          if(!c) return {noCard:true, html:document.body.innerText.slice(0,300)};
          const rows=[];
          for (const el of [c, ...c.querySelectorAll('*')]) {
            const cs=getComputedStyle(el); const r=el.getBoundingClientRect();
            if (el.scrollHeight>el.clientHeight+5 || el.scrollWidth>el.clientWidth+5) rows.push({tag:el.tagName, cls:el.getAttribute('class'), im:el.getAttribute('data-im'), sh:el.scrollHeight, ch:el.clientHeight, sw:el.scrollWidth, cw:el.clientWidth, oy:cs.overflowY, ox:cs.overflowX, rect:[r.x,r.y,r.width,r.height], text:(el.innerText||'').slice(0,40)});
          } return {rows, html:c.outerHTML.slice(0,3000), state:c.getAttribute('data-card-state')};
        }""")
        print(json.dumps(info,ensure_ascii=False,indent=1)[:6000])
        (out/'scroll-probe-S.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf8')
        s.shot(out/'S-100-probe.png')
if __name__=='__main__': main()
