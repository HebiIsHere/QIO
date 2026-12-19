"""Lead consistency checks for the audit deliverables; no source modification."""
import collections, csv, json, pathlib, re
a=pathlib.Path(__file__).resolve().parent.parent; inv=a/"inventory"
rr=[json.loads(l) for l in (inv/"rules.jsonl").open(encoding="utf-8") if l.strip()]
ids=[r["rule_id"] for r in rr]; assert len(ids)==len(set(ids))==66; assert ids==[f"R{i:04d}" for i in range(1,67)]
c=list(csv.DictReader((inv/"rules.csv").open(encoding="utf-8-sig",newline=""))); assert [x["rule_id"] for x in c]==ids; assert all(x["validity"] and x["enforcement_level"] and x["recommended_action"] for x in c)
for r in rr:
    for s in r["sources"]: assert s["path"] and 1<=s["line_start"]<=s["line_end"]
m=list(csv.DictReader((inv/"enforcement-matrix.csv").open(encoding="utf-8-sig",newline=""))); mids=[x["rule_id"] for x in m]
assert len(mids)==82 and len(set(mids))==71; assert set(ids)<=set(mids); assert all(x["enforcement_level"] in {"E3","E2","E1","E0","J","U"} for x in m)
cross=sorted(set(mids)-set(ids)); assert len(cross)==5 and all(x.startswith("AUDIT-C6-") for x in cross)
cf=[json.loads(l) for l in (inv/"conflicts.jsonl").open(encoding="utf-8") if l.strip()]; assert len(cf)==len({x["ref"] for x in cf})==19; idset=set(ids); assert all(x["rule_id"] in idset and set(x["rule_ids"])<=idset for x in cf)
fc=list(csv.DictReader((inv/"file-coverage.csv").open(encoding="utf-8-sig",newline=""))); assert len(fc)==len({x["path"] for x in fc})==6015
idx=json.loads((a/"_work/tracked-index.json").read_text(encoding="utf-8")); assert idx["head"]=="7ca389f0506fe84f60d8b94fe630a7404df64c25"; assert {x["path"] for x in fc}=={x["path"] for x in idx["files"]}
dd=list(csv.DictReader((inv/"documents.csv").open(encoding="utf-8-sig",newline=""))); assert len(dd)==492 and len({x["path"] for x in dd})==492; assert sum(int(x["bytes"]) for x in dd)==8386907 and sum(int(x["git_blob_bytes"]) for x in dd)==8292930; assert {x["path"] for x in dd}=={x["path"] for x in idx["files"] if x["extension"]==".md"}
refs=list(csv.DictReader((inv/"document-references.csv").open(encoding="utf-8-sig",newline=""))); assert len(refs)==1638 and all(x["target_exists_in_baseline"]=="true" for x in refs) and all(x["target_path"] in {d["path"] for d in dd} for x in refs)
stats=json.loads((a/"evidence/token-estimates.json").read_text(encoding="utf-8")); assert stats["results"]["AGENTS.md"]["o200k_base_tokens"]==670
focus=json.loads((a/"evidence/lead-focus-injection.json").read_text(encoding="utf-8")); assert focus["baseline_RADII"]["focus"]==2.6 and focus["mutated_RADII"]["focus"]==2.25
print("PASS: 66 canonical ids; 82 matrix rows with 66 canonical + 5 independent cross-cutting audit topics + 11; conflict/matrix joins; 6015 coverage; 492 docs; 1638 refs; BPE sample")
print("matrix by canonical rule distribution")
# one representative grade strongest positive; provisional caveat captured in reports
rank={"E3":5,"E2":4,"E1":3,"E0":2,"J":1,"U":0}
by=collections.defaultdict(list)
for x in m: by[x["rule_id"]].append(x["enforcement_level"])
g={r["rule_id"]:max(by[r["rule_id"]],key=lambda v:rank[v]) for r in rr}
assert all(g[r["rule_id"]]==r["enforcement_level"] for r in rr)
print(collections.Counter(g.values()), collections.Counter(r["validity"] for r in rr),collections.Counter(r["recommended_action"] for r in rr))