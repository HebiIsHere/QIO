"""Read-only measurement of docs/status.md against scripts/check_docs.py regexes.
Does not import production checker or mutate files. Writes evidence JSON and prints summary."""
import collections, datetime, json, pathlib, re, sys
root = pathlib.Path(__file__).resolve().parents[4]
text = (root/"docs/status.md").read_text(encoding="utf-8")
lines = text.splitlines()
MH = re.compile(r"^###\s+((?:M|P)\d+)\s+—")
SL = re.compile(r"^\s*-\s*\*\*Status：\*\*\s*(\w+)")
heads=[]; statuses=[]; current=None; ms={}; collisions=[]; orphan=[]
for i,line in enumerate(lines,1):
    m=MH.match(line)
    if m:
        current=m.group(1); heads.append((i,current,line[:160])); continue
    s=SL.match(line)
    if s:
        statuses.append((i,s.group(1)))
        if current is None: orphan.append((i,s.group(1),line[:160]))
        else:
            if current in ms: collisions.append({"milestone":current,"old":ms[current],"new":s.group(1),"line":i})
            ms[current]=s.group(1); current=None
heading_missing=[h for h in heads if h[1] not in ms]
heads_by=collections.defaultdict(list)
for i,n,l in heads: heads_by[n].append((i,l))
# Try a tolerant single-H2/H3 milestone reader, just diagnostic not a production patch.
datex=re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
dates=[(i,m.group(0)) for i,l in enumerate(lines,1) for m in datex.finditer(l)]
vis=[d for d in dates if d[1] <= "2026-12-19"]
last=[(i,l.find("最后核对：")+1,l[:140]) for i,l in enumerate(lines,1) if "最后核对：" in l]
out={"baseline":"7ca389f0506fe84f60d8b94fe630a7404df64c25","path":"docs/status.md","bytes":(root/"docs/status.md").stat().st_size,"characters":len(text),"lines":len(lines),"newlines_lf":text.count("\n"),"millestone_headings":len(heads),"heading_counts":{"M":sum(n.startswith("M") for _,n,_ in heads),"P":sum(n.startswith("P") for _,n,_ in heads)},"status_lines":len(statuses),"parsed_dict":len(ms),"parsed_status_counts":dict(collections.Counter(ms.values())),"duplicate_heading_ids":{k:v for k,v in heads_by.items() if len(v)>1},"collisions":collisions,"heading_missing_status_or_overwritten":[h for h in heads if h[1] not in ms],"orphan_status_at_end":orphan,"last_checked_occurrences":len(last),"first_last_checked":{"line":last[0][0],"col":last[0][1],"text":last[0][2]},"last_checked_lines":len(last),"date_literal_count":len(dates),"latest_reachable_date":{"date":max(d[1] for d in vis),"line":max(i for i,d in vis if d==max(x[1] for x in vis))},"h2_p37_context_lines":[{"line":i,"text":l[:200]} for i,l in enumerate(lines,1) if i in range(4479,4489)],"h3_5030_5040_context":[{"line":i,"text":l[:180]} for i,l in enumerate(lines,1) if 6508 <= i <= 6534 and (l.startswith("#") or "Status" in l)]}
(pathlib.Path(__file__).resolve().parent.parent/"evidence/status-structure.json").write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(json.dumps({k:v for k,v in out.items() if k not in ("h2_p37_context_lines","h3_5030_5040_context")},ensure_ascii=False))