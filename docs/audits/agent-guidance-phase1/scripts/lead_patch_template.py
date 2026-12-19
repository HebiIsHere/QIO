"""Lead integration of reviewer-produced CSV schema (NOT a source code patch).
C6 subjects are independent audit themes; do not assign them to unrelated R0016 instruction.
Canonical rules R0001..R0066 stay Agent A inventory; no extra canonical rules."""
import csv, json, pathlib
audit=pathlib.Path(__file__).resolve().parent.parent; inv=audit/"inventory"
p=audit/"scripts"/"agent_c_enforcement_matrix.py"
s=p.read_text(encoding="utf-8")
needle="# Archive / other rules explicit U not affirmative."
insert=('for row in X:\n'
        '    if row["topic_theme"].startswith("C6-") and row["topic_theme"] != "C6-eval-perf-change":\n'
        '        row["rule_id"] = "AUDIT-" + row["topic_theme"]\n'
        '        row["rule_ids"] = ""\n'
        '        row["validity"] = "temporary"\n')
if "AUDIT-\" + row" not in s:
    assert needle in s; s=s.replace(needle,insert+needle,1)
    # The derived first-reviewer / most-protective counts retain all C rows with raw audit IDs. Canonical coverage set is C rules {R0001..R0066}.
    real=next((x for x in s.splitlines() if x.lstrip().startswith("summary=")), None)
    assert real is not None
    s=s.replace("\"covered_rules\":len(primary)", "\"covered_rules\":len({x[\"rule_id\"] for x in X} & {r[\u0027rule_id\u0027] for r in rules}), \"crosscutting_audit_topics\":sorted({x[\"rule_id\"] for x in X} - {r[\u0027rule_id\u0027] for r in rules})")
    s=s.replace("\u0027covered_rules\u0027:len(primary)", "\u0027covered_rules\u0027:len({x[\"rule_id\"] for x in X} & {r[\u0027rule_id\u0027] for r in rules}), \u0027crosscutting_audit_topics\u0027:sorted({x[\"rule_id\"] for x in X} - {r[\u0027rule_id\u0027] for r in rules})")
    # A primary selection below must ignore noncanonical C6 audit rows.
    s=s.replace("primary={r[\u0027rule_id\u0027]:next(x[\u0027enforcement_level\u0027] for x in X if x[\u0027rule_id\u0027]==r[\u0027rule_id\u0027]) for r in rules}", "primary={r[\u0027rule_id\u0027]:next(x[\u0027enforcement_level\u0027] for x in X if x[\u0027rule_id\u0027]==r[\u0027rule_id\u0027]) for r in rules}")
    s=s.replace("\u0027C6 theme key independent; R0016 is only nearest canonical eval/perf anchor, does not claim the original R0016 wording fully covers this topic.", "\u0027Cross-cutting performance audit theme separated after reviewer handoff; not new QIO rule or automatic enforcement.")
    s=s.replace("\"C6 rows anchored R0016; theme keys independent.\"", "\"C6 cross-cutting themes are independent audit keys, not extra canonical rules or existing production guard.\"")
    p.write_text(s,encoding="utf-8",newline="\n")
# Authoritative source for structured rule fields stays A JSONL. Rebuild CSV strings and structured sources explicitly; never JSON-decode A source display strings.
rr=[json.loads(l) for l in (inv/"rules.jsonl").open(encoding="utf-8") if l.strip()]
for _r in rr:
    _r["source_paths"]=";".join(dict.fromkeys(s["path"] for s in _r["sources"]))
    _r["line_start"]=_r["sources"][0]["line_start"]; _r["line_end"]=_r["sources"][0]["line_end"]
    assert isinstance(_r["sources"],list) and all(isinstance(s,dict) for s in _r["sources"])
# Rule-level grade is Lead reviewer synthesis: explicit partial/evidence row grades; explicit U rows do not negate positive evidence. Canonical protection means the strongest applicable result, read scope_limits.
by={}
for x in csv.DictReader((inv/"enforcement-matrix.csv").open(encoding="utf-8-sig",newline="")): by.setdefault(x["rule_id"],[]).append(x)
order={"E3":5,"E2":4,"E1":3,"E0":2,"J":1,"U":0}
for r in rr:
    rows=by.get(r["rule_id"],[])
    if not rows: continue
    r["enforcement_level"]=max((x["enforcement_level"] for x in rows),key=lambda v:order[v])
    # Unknown for inspected theme uses separate reviewer rows; strongest positive not automatically counts unreviewed archive.
    if r["enforcement_level"]=="U" and r["recommended_action"]=="automate": r["recommended_action"]="investigate"
    if r["enforcement_level"] in ("E1","E2","E3") and r["recommended_action"]=="keep" and r["validity"]=="active" and r["rule_id"] not in ("R0006",): r["recommended_action"]="automate" if r["enforcement_level"]!="E3" else "keep"
    # Start with safety, truth semantics/simplify retained; some E2 might better keep, note advice not mandate.
    if r["rule_id"] in ("R0013","R0014","R0019","R0020","R0022","R0024","R0026","R0027","R0038","R0017","R0010"): r["recommended_action"]="keep"
    if r["rule_id"] in ("R0002","R0031"): r["recommended_action"]="automate"
    r["reviewer"]="agent-a 清点；agent-c 保护主审；Lead 仅统一口径与字段（未独立重做全审）"
fields=list(rr[0].keys())
with (inv/"rules.csv").open("w",encoding="utf-8",newline="") as f:
    w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore"); w.writeheader(); w.writerows(rr)
with (inv/"rules.jsonl").open("w",encoding="utf-8",newline="") as f:
    for r in rr: f.write(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n")
print("rules",len(rr))