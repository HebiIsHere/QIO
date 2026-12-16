import json, html, datetime
from pathlib import Path
ROOT=Path(r"D:\qio-dev\QIO_Phase3A_Closeout")
def load(p,enc="utf8"): return json.loads(Path(p).read_text(encoding=enc))
def svg_line(series, width=760, height=220, title="", ylabel=""):
    allv=[v for s in series for v in s["values"] if isinstance(v,(int,float))]
    if not allv: return "<p>no data</p>"
    lo=min(allv); hi=max(allv); hi=hi if hi>lo else lo+1
    pad=40; w=width-pad*2; h=height-pad*2
    def x(i,n): return pad + (w*i/(n-1) if n>1 else 0)
    def y(v): return pad+h-(v-lo)/(hi-lo)*h
    parts=['<svg viewBox="0 0 %d %d" class="chart"><text x="%d" y="18" class="ct">%s</text>'%(width,height,pad,html.escape(title))]
    for s in series:
        pts=" ".join("%.1f,%.1f"%(x(i,len(s["values"])),y(v)) for i,v in enumerate(s["values"]) if isinstance(v,(int,float)))
        parts.append('<polyline fill="none" stroke="%s" stroke-width="2" points="%s" />'%(s["color"],pts))
    parts.append('<text x="%d" y="%d" class="ax">%s min %.2f / max %.2f</text></svg>'%(pad,height-8,html.escape(ylabel),lo,hi))
    return "".join(parts)
def svg_bars(labels, a, b, title, width=760, height=260):
    hi=max([v for v in a+b if isinstance(v,(int,float))]+[1]); pad=45; w=width-pad*2; h=height-pad*2; n=len(labels); bw=w/max(1,n*2.5)
    parts=['<svg viewBox="0 0 %d %d" class="chart"><text x="%d" y="18" class="ct">%s</text>'%(width,height,pad,html.escape(title))]
    for i,l in enumerate(labels):
        x0=pad+i*w/n; va=a[i] if isinstance(a[i],(int,float)) else 0; vb=b[i] if isinstance(b[i],(int,float)) else 0
        ha=va/hi*h; hb=vb/hi*h
        parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="#8b5cf6" />'%(x0,pad+h-ha,bw,ha))
        parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="#14b8a6" />'%(x0+bw+2,pad+h-hb,bw,hb))
        parts.append('<text x="%.1f" y="%d" class="ax">%s</text>'%(x0,height-8,html.escape(str(l))))
    parts.append("</svg>")
    return "".join(parts)
def main():
    m=load(ROOT/"raw/performance/matrix-BT-summary.json","utf-16")
    end=load(ROOT/"raw/endurance/T-60min.json") if (ROOT/"raw/endurance/T-60min.json").exists() else {}
    rows={(r["scenario"],r["version"],r["action"]):r for r in m["rows"]}
    scenarios=["s500x100","s1000x200","s1000x0","s1000x200x0","s1000x200x520"]
    actions=["dragCard","dragGroup","pan","zoom"]
    charts=[]
    for sc in scenarios:
        a=[]; b=[]
        for act in actions:
            sa=rows[(sc,"B",act)]["stats"]; sb=rows[(sc,"T",act)]["stats"]
            a.append(sa["median"] if sa else None); b.append(sb["median"] if sb else None)
        charts.append(svg_bars(actions,a,b,sc+" median ms (purple B, teal T)"))
    snaps=end.get("cycle_snapshots",[])
    heap=[round(x["heapUsed"]/1048576,2) for x in snaps]
    nodes=[x["dom"]["nodes"] for x in snaps]
    listeners=[x["dom"]["jsEventListeners"] for x in snaps]
    live=[x["live"]["all"] for x in snaps]
    def series(vals,color): return {"values":vals,"color":color}
    charts.append(svg_line([series(heap,"#8b5cf6")],title="T 60min JS heap MiB (natural, no forced GC)",ylabel="MiB"))
    charts.append(svg_line([series(nodes,"#f97316"),series(live,"#14b8a6")],title="T 60min DOM nodes (orange) vs live elements (teal)",ylabel="nodes"))
    charts.append(svg_line([series(listeners,"#ef4444")],title="T 60min JS event listeners",ylabel="listeners"))
    ps=end.get("process_samples",[])
    if ps:
        charts.append(svg_line([series([round(x.get("browserRssSum",0)/1048576,1) for x in ps],"#0ea5e9"),series([round(x.get("backendRss",0)/1048576,1) for x in ps],"#a855f7")],title="T 60min browser RSS (blue) vs backend RSS (purple) MiB",ylabel="MiB"))
    imgs=["screenshots/T/01-reply.png","screenshots/T/04-board-after-zoom-pan.png","screenshots/T/05-settings.png","screenshots/T/06-planet-open.png","screenshots/B/04-board-after-zoom-pan.png"]
    img_html="".join('<figure><img src="%s" loading="lazy"><figcaption>%s</figcaption></figure>'%(p,p) for p in imgs)
    table_rows="".join('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'%(r["scenario"],r["version"],r["action"],r["stats"]["n"] if r["stats"] else "N/A",r["stats"]["median"] if r["stats"] else "N/A") for r in m["rows"])
    end_rows="".join('<tr><td>%s</td><td>%.2f</td><td>%s</td><td>%s</td><td>%s</td></tr>'%(x["label"],x["heapUsed"]/1048576,x["dom"]["nodes"],x["live"]["all"],x["dom"]["jsEventListeners"]) for x in snaps)
    doc='''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>QIO Phase 3A Closeout Report</title><style>body{font-family:Segoe UI,Arial,sans-serif;margin:24px;background:#f8fafc;color:#0f172a}h1{color:#7c3aed}section{background:white;border:1px solid #e2e8f0;border-radius:12px;padding:18px;margin:18px 0}.chart{width:100%;max-width:900px;background:#fff;border:1px solid #e2e8f0;border-radius:8px;margin:8px 0}.ct{font-size:14px;font-weight:600;fill:#0f172a}.ax{font-size:11px;fill:#475569}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #cbd5e1;padding:4px 6px}th{background:#f1f5f9}figure{display:inline-block;width:45%;vertical-align:top;margin:8px}figure img{width:100%;border:1px solid #cbd5e1}figcaption{font-size:12px;color:#475569}.ok{color:#047857;font-weight:700}</style></head><body><h1>QIO 0.3.8 Phase 3A Closeout — Visual Acceptance Report</h1><p>B 4bc9d0e3 · S fd75a29e · T c9cd5f84 · generated %s</p><section><h2>Status</h2><p class="ok">F-01 fixed · F-06 test-tool attribution · core matrix 10 valid samples/version · S1/S5 retest · desktop B/T functional/visual · targeted regression 87/87</p><p>60-minute endurance: %d snapshots, %d actions, %d errors, actual %s s.</p></section><section><h2>Performance charts (actual medians)</h2>%s</section><section><h2>60-minute endurance charts</h2>%s<table><tr><th>label</th><th>heap MiB</th><th>DOM nodes</th><th>live elements</th><th>listeners</th></tr>%s</table></section><section><h2>B/T matrix summary</h2><table><tr><th>scenario</th><th>version</th><th>action</th><th>n</th><th>median ms</th></tr>%s</table></section><section><h2>Real desktop screenshots (Tauri Release)</h2>%s</section><section><h2>Unresolved / limitations</h2><p>CUA getApp timed out; desktop UI automation used WebView2 CDP + Windows screen capture. S4 zoom B→T -11.3% is baseline-to-S difference; T/S interactive code identical. Desktop process snapshots are single post-scenario snapshots. No full test suite, no CI, no real paid model.</p></section></body></html>'''
    doc=doc.replace('%','%%').replace('%%s','%s').replace('%%d','%d')
    doc=doc%(datetime.datetime.now().isoformat(),len(snaps),len(end.get("actions",[])),len(end.get("errors",[])),end.get("actualDurationSec","pending"),"".join(charts[:5]),"".join(charts[5:]),end_rows,table_rows,img_html)
    (ROOT/"report.html").write_text(doc,encoding="utf8")
    print("wrote report.html",len(doc))
if __name__=="__main__": main()
