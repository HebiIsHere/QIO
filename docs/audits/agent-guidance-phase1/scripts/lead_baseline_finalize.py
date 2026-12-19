"""Lead finalizes E baseline inventories against canonical reviewer data, without changing original source contents."""
import csv, hashlib, json, pathlib
a=pathlib.Path(__file__).resolve().parent.parent; root=a.parents[2]
b=json.loads((a/"baseline/baseline.json").read_text(encoding="utf-8"))
rr=[json.loads(x) for x in (a/"inventory/rules.jsonl").open(encoding="utf-8") if x.strip()]
b["counts"].pop("enforcement_c_primary",None)  # superseded scaffold numbers, never current or A-initial; remove ambiguous label
for _k in ("enforcement_note","enforcement_c_primary_final","enforcement_c_rows"): b["counts"].pop(_k,None)
mm=list(csv.DictReader((a/"inventory/enforcement-matrix.csv").open(encoding="utf-8-sig",newline="")))
b["counts"]["enforcement_rule_level_final"]=dict(__import__("collections").Counter(x["enforcement_level"] for x in rr))
b["counts"]["enforcement_c_rows_stage2"]=dict(__import__("collections").Counter(x["enforcement_level"] for x in mm))
b["counts"]["enforcement_note"]="Final rule-level Lead synthesis from applicable reviewer evidence rows in enforcement-matrix.csv; not affirmative all-rows coverage. E3=0; E0 not affirmatively assigned in v2 because uncertified rules classified U. E1/E2 types per user taxonomy. Old A initial grades remain in A seed; C review raw lines remain matrix rows with cross-cutting themes separated."
b["baseline_source_artifacts_never_edited"]=True
b["counts"]["recommended_actions"]=dict(__import__("collections").Counter(x["recommended_action"] for x in rr))
# Instruction manifest is physical 22-row file-source set, not a row for each rule. Verify sizes against Git canonical index.
rows=list(csv.DictReader((a/"baseline/instruction-manifest.csv").open(encoding="utf-8-sig",newline="")))
idx={x["path"]:x for x in json.loads((a/"_work/tracked-index.json").read_text(encoding="utf-8"))["files"]}
assert len(rows)==22 and len({r["path"] for r in rows})==22
for r in rows: assert r["path"] in idx and int(r["bytes"])==int(__import__("subprocess").check_output(["git","-C",str(root),"cat-file","-s","7ca389f0506fe84f60d8b94fe630a7404df64c25:"+r["path"]]).strip()), r["path"]
b["counts"]["instruction_manifest_rows"]=22; b["counts"]["instruction_manifest_note"]="Physical provenance/candidate guidance files; full 66 rule index separate at baseline/rules-index.csv. Not all 22 are injected agent instructions."
ri=list(csv.DictReader((a/"baseline/rules-index.csv").open(encoding="utf-8-sig",newline="")))
assert [r["rule_id"] for r in ri]==[r["rule_id"] for r in rr]
# Keep pre-review seed as provenance but add final canonical fields to all rows.
fin={r["rule_id"]:r for r in rr}
fields=list(ri[0].keys())+["final_validity","final_enforcement_level","final_recommended_action","reviewer_final"]
for r in ri:
    f=fin[r["rule_id"]]; r.update(final_validity=f["validity"],final_enforcement_level=f["enforcement_level"],final_recommended_action=f["recommended_action"],reviewer="Lead统一审查口径；原A初始等级保留在原列")
with (a/"baseline/rules-index.csv").open("w",encoding="utf-8",newline="") as f:
    w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore"); w.writeheader(); w.writerows(ri)
b["counts"]["rules_index_rows"]=66; b["counts"]["rules_index_note"]="Rule index includes A initial enforcement plus appended canonical final columns. Initial values not protection evidence."; b["counts"]["rules_validity"]=dict(__import__("collections").Counter(x["validity"] for x in rr))
b["canonical_sources"]=["../inventory/rules.jsonl", "../inventory/enforcement-matrix.csv", "../inventory/file-coverage.csv"]
b["counts"]["enforcement_c_rows_stage2"]=dict(__import__("collections").Counter(x["enforcement_level"] for x in mm))
b["source_artifact_sha256"]={"AGENTS.md":hashlib.sha256((root/"AGENTS.md").read_bytes()).hexdigest(),"rules.jsonl":hashlib.sha256((a/"inventory/rules.jsonl").read_bytes()).hexdigest(),"enforcement-matrix.csv":hashlib.sha256((a/"inventory/enforcement-matrix.csv").read_bytes()).hexdigest()}
(a/"baseline/baseline.json").write_text(json.dumps(b,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(b["counts"])