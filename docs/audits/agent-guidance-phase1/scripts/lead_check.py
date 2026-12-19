"""Lead read-only schema checks and canonical reviewer integration for rule inventory.
--integrate writes ONLY the audit inventory: normalize grades, separate proposed sub-rules for C themes.
No application code or tests touched."""
import argparse, collections, csv, json, pathlib, re, sys
p=argparse.ArgumentParser(); p.add_argument("--integrate",action="store_true"); p.add_argument("--list",action="store_true"); a=p.parse_args()
audit=pathlib.Path(__file__).resolve().parent.parent; inv=audit/"inventory"
rr=list(csv.DictReader((inv/"rules.csv").open(encoding="utf-8-sig",newline="")))
mm=list(csv.DictReader((inv/"enforcement-matrix.csv").open(encoding="utf-8-sig",newline="")))
by=collections.defaultdict(list)
for x in mm: by[x["rule_id"]].append(x)
if a.integrate:
    for r in rr:
        prop=[x for x in by[r["rule_id"]] if not x["topic_theme"].startswith("C-other-") and x["topic_theme"] not in ("C-archive-superseded","C-archive-obsolete")]
        if not prop: continue
        # Conservative reviewer canonical grade: explicit E/U evidence categories have priority; mixed J/E by strongest positive code evidence, but metadata kept as partial.
        grades={x["enforcement_level"] for x in prop}
        if "E2" in grades: r["enforcement_level"]="E2"
        elif "E1" in grades: r["enforcement_level"]="E1"
        elif "U" in grades: r["enforcement_level"]="U"
        elif grades=={"J"}: r["enforcement_level"]="J"
        # Evidence breadth not count; emphasize partial even when any test exists.
        if r["enforcement_level"] in ("E1","E2") and r["validity"]=="active": r["recommended_action"]="automate" if r["rule_id"] not in ("R0002","R0010","R0013","R0014","R0017","R0019","R0020","R0022","R0026","R0027","R0031","R0038") else (r["recommended_action"] if r["recommended_action"] in ("simplify","keep") else "keep")
    # Separate unanchored cross-cutting reviewer observations rather than inflating rules.
    extras=[
        {"category":"performance-contract","subject":"性能优化后的长期约束（C6审计主题，不是新增一条产品命令）","requirement":"必须验证版本一致性、未提交保护、分页/记录、预览、裁剪/轻量/图片池共享生命周期、缩略图调度、后端并发响应等；区分已有局部测试/实现与未整体测量。","sources":"docs/performance/phase4a1-data/fix-round/README.md 等；以 reviewer source 显式行范围见原C矩阵","scope":"性能敏感改动与后续验证设计","audience":"开发/评审","validity":"temporary","reviewer":"agent-c主题审查；Lead拆为若将长期化需另行确认的提案","recommended_action":"investigate"},
        {"category":"security","subject":"Trace 预览与内存边界（C6主题，非新永久规范）","requirement":"Trace/预览/事件队列是局部有界且分页，不能外推全部输出均有界或为零拷贝解码保证；应评估新增sink是否有界限。","sources":"reviewer C matrix C6-trace-preview-limits","scope":"Trace、预览、SSE内存；尚未证实具体性能阈值","audience":"性能/安全评审","validity":"temporary","reviewer":"agent-c与Lead；只列审计主题","recommended_action":"investigate"},
        {"category":"docs-governance","subject":"检查器名称与覆盖范围须如实陈述","requirement":"开发指引不能把存在检查器写成语义完整保证；状态同步检查只覆盖编号/枚举/否定词，未监控每个视觉常量或三份文档的全部状态值；未来需新增缺口测试后再信任。","sources":"scripts/check_docs.py；findings/automation-coverage.md；Lead证据","scope":"开发指引自身的质量约束","audience":"规范维护者","validity":"active","reviewer":"Lead综合B/C证据","recommended_action":"simplify"},
    ]
    for i,x in enumerate(extras,67):
        x.update({"rule_id":f"R{i:04d}","sources":[],"implementation_status":"unverified","enforcement_level":"U" if x["category"] in ("performance-contract","security") else "E1","related_code":[],"tests":[],"conflicts":[],"evidence":"审计主题，不作仓库现成保护或规范承诺；C6主题来源在原矩阵R0016六行，不是七条规范。","confidence":"provisional","source_excerpts":[]})
        rr.append(x)
    # Write csv preserving original columns plus extensions; use standard CSV quoting.
    fields=list(rr[0].keys())
    with (inv/"rules.csv").open("w",encoding="utf-8",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore"); w.writeheader(); w.writerows(rr)
    with (inv/"rules.jsonl").open("w",encoding="utf-8",newline="") as f:
        for r in rr: f.write(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n")
print("rules",len(rr),collections.Counter(x["validity"] for x in rr),"actions",collections.Counter(x["recommended_action"] for x in rr))
print("levels",collections.Counter(r["enforcement_level"] for r in rr))
mm=list(csv.DictReader((inv/"enforcement-matrix.csv").open(encoding="utf-8-sig",newline="")))
by=collections.defaultdict(list)
for x in mm: by[x["rule_id"]].append(x)
print("rows",len(mm),"covered",len(by),"levels",collections.Counter(x["enforcement_level"] for x in mm))
if a.list:
    for r in rr: print(r["rule_id"],r["category"],r["subject"][:34],r["validity"],r["enforcement_level"],r["recommended_action"],[(x["topic_theme"],x["enforcement_level"]) for x in by.get(r["rule_id"],[])])