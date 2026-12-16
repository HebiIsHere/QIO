import json, datetime, sys
from pathlib import Path
ROOT=Path(r"D:\qio-dev\QIO_Phase3A_Closeout")
d=json.loads((ROOT/"raw/endurance/T-60min.json").read_text(encoding="utf8"))
start=datetime.datetime.fromisoformat(d["started"])
def dt(x): return datetime.datetime.fromisoformat(x["t"])
snaps=d.get("cycle_snapshots",[])
ps=d.get("process_samples",[])
rows=[]
for m in [0,5,10,15,30,45,60]:
    target=start+datetime.timedelta(minutes=m)
    s=min(snaps,key=lambda x:abs((dt(x)-target).total_seconds())) if snaps else None
    p=min(ps,key=lambda x:abs(x.get("elapsedSec",0)-m*60)) if ps else None
    rows.append({"minute":m,"snapshot":s,"process":p})
final=next((x for x in reversed(snaps) if x.get("gc")),snaps[-1] if snaps else None)
summary={"started":d.get("started"),"finished":d.get("finished"),"actualDurationSec":d.get("actualDurationSec"),"actions":len(d.get("actions",[])),"errors":d.get("errors",[]),"snapshots":len(snaps),"processSamples":len(ps),"rows":rows,"finalGC":final}
(ROOT/"raw/endurance/T-60min-summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
lines=["| 时间 | JS 堆 MiB | DOM 节点 | Live DOM | 监听器 | 浏览器 RSS MiB | 后端 RSS MiB |","|---|---:|---:|---:|---:|---:|---:|"]
for r in rows:
    s=r["snapshot"]; p=r["process"]
    if not s: continue
    lines.append("| %d 分钟 | %.2f | %s | %s | %s | %.1f | %.1f |"%(r["minute"],s["heapUsed"]/1048576,s["dom"]["nodes"],s["live"]["all"],s["dom"]["jsEventListeners"],(p.get("browserRssSum",0)/1048576 if p else 0),(p.get("backendRss",0)/1048576 if p else 0)))
if final:
    lines.append("")
    lines.append("Final forced GC: heap %.2f MiB, DOM nodes %s, live elements %s, listeners %s, documents %s."%(final["heapUsed"]/1048576,final["dom"]["nodes"],final["live"]["all"],final["dom"]["jsEventListeners"],final["dom"]["documents"]))
lines.append("")
lines.append("Actual duration: %s s; actions: %d; errors: %d; snapshots: %d; process samples: %d."%(d.get("actualDurationSec"),len(d.get("actions",[])),len(d.get("errors",[])),len(snaps),len(ps)))
table="\n".join(lines)
rp=ROOT/"report.md"
txt=rp.read_text(encoding="utf8")
import re
if "{{ENDURANCE}}" in txt:
    txt=txt.replace("{{ENDURANCE}}",table)
else:
    txt=re.sub(r"## 4\. 60-minute endurance on T\n.*?\n## 5\.", "## 4. 60-minute endurance on T\n"+table+"\n\n## 5.", txt, flags=re.S)
rp.write_text(txt,encoding="utf8")
# copy summary to repo docs data
repo=Path(r"D:\qio-dev\worktrees\qio-p3a-closeout\docs\performance\phase3a-data\closeout")
(repo/"T-60min-summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
print(table)
