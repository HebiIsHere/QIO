"""Agent A guidance inventory: authored seed -> validated rules + tracked-file coverage.
Read-only with respect to the repository. Only writes --out-dir (audit inventory).
Usage: python scripts/agent_a_inventory.py --repo . --baseline 7ca389f0506fe84f60d8b94fe630a7404df64c25 --tracked-index docs/audits/agent-guidance-phase1/_work/tracked-index.json --out-dir docs/audits/agent-guidance-phase1/inventory
No dependencies, no network, no test/build commands, no repo writes. Source read via git show baseline:path.
"""
from __future__ import annotations
import argparse, csv, json, re, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve()
DEFAULT_BASELINE = "7ca389f0506fe84f60d8b94fe630a7404df64c25"

def parse_source(spec):
    m = re.fullmatch(r"(.+):(\d+)-(\d+)", spec)
    if not m:
        raise ValueError("Bad source spec: " + spec)
    a, b = int(m.group(2)), int(m.group(3))
    if a < 1 or b < a:
        raise ValueError("Bad source range: " + spec)
    return {"path": m.group(1), "line_start": a, "line_end": b}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=str(ROOT.parents[4]))
    ap.add_argument("--baseline", default=DEFAULT_BASELINE)
    ap.add_argument("--tracked-index", default=None)
    ap.add_argument("--seed", default=str(ROOT.parent / "agent_a_rules_seed.json"))
    ap.add_argument("--out-dir", default=str(ROOT.parents[1] / "inventory"))
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    if head != a.baseline:
        raise SystemExit("HEAD mismatch: " + head)
    idx_path = Path(a.tracked_index) if a.tracked_index else repo / "docs/audits/agent-guidance-phase1/_work/tracked-index.json"
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    if idx.get("head") != a.baseline or idx.get("tracked_count") != len(idx["files"]):
        raise SystemExit("Tracked index does not match baseline/count")
    indexed = sorted(f["path"] for f in idx["files"])
    cache = {}
    def lines(path):
        if path not in cache:
            cache[path] = subprocess.check_output(["git", "-C", str(repo), "show", a.baseline + ":" + path], text=True, encoding="utf-8").splitlines()
        return cache[path]
    seed = json.loads(Path(a.seed).read_text(encoding="utf-8"))
    out = []
    all_sources = set()
    for i, r in enumerate(seed["rules"], 1):
        rr = dict(r)
        rid = "R%04d" % i
        if rr["category"].startswith("historical") or rr["subject"].startswith("NEXT-TASK"):
            rr.setdefault("validity", "superseded")
        sources = [parse_source(s) for s in r["sources"]]
        excerpts = []
        for s in sources:
            if s["path"] not in indexed:
                raise SystemExit("%s %s not tracked" % (rid, s["path"]))
            ls = lines(s["path"])
            if s["line_end"] > len(ls):
                raise SystemExit("%s %s out of range: %d > %d" % (rid, s["path"], s["line_end"], len(ls)))
            excerpts.append({"path": s["path"], "lines": s["line_start"], "line_end": s["line_end"], "excerpt": "\n".join(ls[s["line_start"]-1:s["line_end"]])[:1800]})
            all_sources.add(s["path"])
        keyorder = ["rule_id", "category", "subject", "requirement", "sources", "scope", "audience", "validity", "implementation_status", "enforcement_level", "related_code", "tests", "conflicts", "recommended_action", "evidence", "confidence", "reviewer"]
        combined = {"rule_id": rid}
        for k in keyorder[1:]:
            combined[k] = rr.get(k, "")
        combined["sources"] = sources
        combined["source_excerpts"] = excerpts
        combined["row_basis"] = "逐项独立约束；非搜索命中计数；历史条款为分组提炼。"
        out.append(combined)
    inv = Path(a.out_dir)
    inv.mkdir(parents=True, exist_ok=True)
    with (inv / "rules.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    csv_fields = ["rule_id","category","subject","requirement","source_paths","sources","line_start","line_end","scope","audience","validity","implementation_status","enforcement_level","related_code","tests","conflicts","recommended_action","evidence","confidence","reviewer"]
    with (inv / "rules.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
        w.writeheader()
        for r in out:
            p = r["sources"][0]
            row = dict(r)
            row["source_paths"] = ";".join(dict.fromkeys(s["path"] for s in r["sources"]))
            row["sources"] = "; ".join("%s:%d-%d" % (s["path"], s["line_start"], s["line_end"]) for s in r["sources"])
            row["line_start"] = p["line_start"]
            row["line_end"] = p["line_end"]
            w.writerow(row)
    # Coverage: one row per tracked path from Lead's sole index. Status is based on actual work,
    # not a filename regex claim of having read content. No file contents are copied.
    status_map = {}
    def mark(paths, purpose, validity, status, category=None):
        for p in paths:
            status_map[p] = (category, purpose, validity, status)
    mark(["AGENTS.md"], "根开发准则（现行）；逐项拆出规则", "active", "reviewed-rules-full", "agent-guidance")
    mark(["_AGENT-COMMON.md", "_IML-COMMON.md", "_QIO032-SHELL-COMMON.md"], "历史轮次协作公约/冻结契约；按主题提炼为历史规则，不逐字复制", "superseded", "reviewed-rules-full-historical", "historical-guidance")
    mark(["NEXT-TASK.md", "COORDINATION-A.md"], "过期任务指针/主智能体协调信；仅核对为历史非通用规范", "obsolete", "reviewed-rules-full-obsolete", "historical-guidance")
    mark(["README.md"], "产品定位/运行/边界与文档入口；读取全文、登记相关约束", "active", "reviewed-rules-and-coverage", "readme")
    mark(["package.json", ".gitattributes", ".gitignore", ".python-version", "LICENSE", "THIRD-PARTY-NOTICES.md"], "根配置/许可证/生成声明；只核对路径与适用文本，不读取锁文件/大声明", "active", "coverage-metadata", "root-meta")
    mark(["docs/QIO-Terminology.md"], "产品术语规范；读取全篇，规则范围为止，产物条款仅登记为模型可见文本", "active", "reviewed-rules-full", "terminology")
    mark(["docs/frontend-design.md", "docs/frontend-requirements.md"], "前端设计旧基准+后续修订；识别时效/冲突并按独立条款提炼", "conflicting", "reviewed-rules-full-with-currency-notes", "frontend-design")
    mark(["docs/superpowers/specs/2026-08-09-qio-frontend-design.md"], "正式前端设计规范v2含v2.1-v2.4；重点读取前言/视觉/§12-15，其余仅提纲/抽样", "active", "reviewed-sampled-rules", "frontend-design")
    mark(["docs/superpowers/specs/2026-09-15-visual-language-phase4-design.md"], "第四阶段视觉语言规范v3；读取目标/§2.6/§3-9", "active", "reviewed-rules-partial", "frontend-design")
    mark(["docs/frontend-components.md"], "组件级设计/滚动与宽度原语；仅提纲，不推断行级规则", "uncertain", "indexed-outline-only", "frontend-design")
    mark(["docs/architecture.md"], "结构与契约；读取§1-11及§4.5.1/§7/§9等，后部§12/§21-23仅提纲未逐条拆", "active", "reviewed-sections-1-11-rules", "architecture")
    mark(["docs/status.md"], "当前实作状态/历史验收快照；读取开头与部分段落，以1-60行为入口/不把验收数当规则", "active", "sampled-status-only", "status-evidence")
    mark(["docs/SETUP.md"], "跑法/构建/发布/第三方合规；读取到第260行，提取相关开发规则，本次不执行安装/发布", "active", "reviewed-rules-partial", "setup")
    mark(["docs/compliance.md"], "第三方声明生成/校验口径；读取全文并拆规则", "active", "reviewed-rules-full", "compliance")
    mark(["docs/longterm-testing.md"], "长期测试护栏清单；读取全文，全部是其声明口径，未自行运行这些测试", "active", "reviewed-rules-full", "testing-policy")
    mark(["docs/security/tool-execution-isolation.md"], "工具执行隔离威胁模型/边界；读取摘录行段，其他正文不认定逐条规则", "active", "sampled-rules", "security-evidence")
    mark(["docs/performance/phase3b-contract.md"], "2026-12-17冻结性能协作契约；读前言及所有权头部，作为本轮临时专项证据参考，不自动永久化", "temporary", "reviewed-rules-head-and-validity", "performance-contract")
    mark(["docs/performance/phase4a1.md", "docs/performance/phase3b.md"], "近期性能验收报告/实测；仅read开场与标题/少量内容，历史证据不当长期规则", "active", "sampled-report-not-rule-source", "performance-evidence")
    mark(["docs/superpowers/plans/2026-10-12-unified-cards-media-preview-contract.md"], "统一文字卡/持续许可/预览/多媒体冻结契约（2026-10-12）；grep关键条款供交叉引用，仅片段核对不作全量逐条规范", "uncertain", "sampled-cross-reference-not-full-decomposition", "historical-contract")
    mark([".github/workflows/ci.yml", ".github/workflows/targeted-verify.yml", ".github/actions/verify-checkout/action.yml"], "CI/定向验证workflow契约；C主审自动化覆盖，A仅读开头部分用于规则证据", "active", "sampled-by-a-c-owns-protection", "automation")
    mark(["backend/pyproject.toml", "frontend/package.json", "frontend/vitest.config.ts"], "依赖/脚本/测试配置；仅用于验证入口的引用，不把脚本名称等同实测覆盖", "active", "coverage-metadata", "build-config")
    mark(["frontend/src/composables/usePlanetScene.ts"], "星球相机生产代码；读RADII/相关注释用于核实根AGENTS聚焦距离冲突", "conflicting", "sampled-conflict-evidence", "frontend-code")
    mark(["frontend/src/design-guards.test.ts"], "前端设计文本守卫测试；读前75行并由C实核全13个it（A不声称执行测试）", "active", "sampled-guard-test-c-verified", "frontend-test")
    mark(["backend/src/agent/security/instructions.py", "backend/src/agent/api/bus.py", "backend/src/agent/trace/redact.py", "backend/src/agent/storage/migrate.py"], "生产策略/事件脱敏/迁移代码仅用于规则证据的定位；不是开发指示来源（instructions.py是产品指令授权实现）", "active", "sampled-related-code-not-guidance", "backend-code")
    mark(["backend/src/agent/prompts.py"], "产品模型提示词实现；仅登记为产品文本，未纳入开发指令", "active", "coverage-product-prompt-not-dev-rule", "model-prompt-product")
    # class by path/ext (name-based coverage categories only; not content claims)
    rows = []
    for fe in idx["files"]:
        p = fe["path"]; ext = fe["extension"]
        cat, purpose, val, status = status_map.get(p, ("", "", "", ""))
        if not cat:
            top = p.split("/")[0]
            if top == "backend" and p.startswith("backend/tests/"):
                cat, purpose, val, status = "backend-test", "后端测试/夹具（仅索引，未逐文件读内容）", "uncertain", "indexed-not-reviewed"
            elif top == "backend" and p.startswith("backend/evals/"):
                cat, purpose, val, status = "backend-eval", "离线评测数据/夹具（仅索引）", "uncertain", "indexed-not-reviewed"
            elif top == "backend" and p.startswith("backend/src/"):
                cat, purpose, val, status = "backend-source", "后端生产源码（仅索引；A只对少量文件定位相关证据）", "uncertain", "indexed-not-reviewed"
            elif top == "frontend" and (p.startswith("frontend/src-tauri/") or p.startswith("frontend/src-tauri")):
                cat, purpose, val, status = "frontend-rust", "Tauri Rust壳源码/资源（仅索引）", "uncertain", "indexed-not-reviewed"
            elif top == "frontend" and "/__tests__/" in p or p.startswith("frontend/tests/") or re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", p):
                cat, purpose, val, status = "frontend-test", "前端测试（仅索引，未逐文件读）", "uncertain", "indexed-not-reviewed"
            elif top == "frontend":
                cat, purpose, val, status = "frontend-source", "前端生产源码/资源（仅索引；A只对少量文件定位证据）", "uncertain", "indexed-not-reviewed"
            elif top == "scripts":
                cat, purpose, val, status = "scripts", "维护/验证/历史验收脚本（仅索引；不因名字认定接入CI或有效）", "uncertain", "indexed-not-reviewed"
            elif top == "docs":
                if p.startswith("docs/performance/") or p.startswith("docs/releases/") or re.search(r"(reports?|verification|evidence|delivery|acceptance|matrix|shots)", p, re.I) or ext in (".png",".json",".mjs",".xlsx",".jsonl"):
                    cat, purpose, val, status = "docs-historical-evidence", "历史验收报告/数据/截图/交付证据（仅按路径分类，不当活跃规则）", "uncertain", "indexed-not-rule-source"
                elif p.startswith("docs/plans/") or p.startswith("docs/superpowers/plans/") or p.startswith("docs/superpowers/notes/"):
                    cat, purpose, val, status = "docs-plan-note", "计划/实施笔记（历史候选，仅索引；未按文件名当作活跃义务）", "uncertain", "indexed-not-reviewed"
                else:
                    cat, purpose, val, status = "docs-other", "其他设计/契约/说明文档（仅索引，未逐文审查）", "uncertain", "indexed-not-reviewed"
            elif top in ("_evidence","_lead-logs","_r9-evidence","_r9f-evidence","_r9g-evidence","_r9h-evidence") or top.startswith("_r9") or top.startswith("$base"):
                cat, purpose, val, status = "historical-evidence", "历史运行/审计证据目录（仅索引；疑含日志不读取；不视作规范）", "obsolete", "indexed-not-rule-source"
            elif top == "licenses":
                cat, purpose, val, status = "license-data", "第三方许可证全文/清单/脚本（仅索引，未读锁声明内容）", "active", "indexed-not-reviewed"
            elif ext in (".png",".jpg",".jpeg",".gif",".webp",".ico",".svg"):
                cat, purpose, val, status = "image", "图像资源（未读）", "uncertain", "indexed-not-inspected-binary-image"
            elif ext in (".log",".zip",".exe",".woff",".woff2",".ttf",".onnx",".lock") or ext == "(none)" and p.endswith("lock"):
                cat, purpose, val, status = "binary-or-log-or-lock", "日志/锁/归档/二进制等（仅索引，默认不读内容）", "uncertain", "indexed-not-inspected"
            else:
                cat, purpose, val, status = "other", "其他已跟踪文件（仅索引，未逐文审查）", "uncertain", "indexed-not-reviewed"
        rows.append({"path": p, "directory": fe["directory"], "extension": fe["extension"], "bytes": fe["bytes"], "git_blob": fe["git_blob"], "category": cat, "purpose": purpose, "validity": val, "review_status": status})
    with (inv / "file-coverage.csv").open("w", encoding="utf-8", newline="") as f:
        fields = ["path","category","purpose","validity","review_status","directory","extension","bytes","git_blob","rule_ids"]
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader()
        for row in rows:
            row = dict(row)
            row["rule_ids"] = ""
            w.writerow(row)
    # Summary auditable counts
    from collections import Counter
    summ = {"baseline": a.baseline, "head_verified": True, "seed": str(Path(a.seed).name), "rule_count": len(out), "category_counts": dict(Counter(r["category"] for r in out)), "validity_counts": dict(Counter(r["validity"] for r in out)), "enforcement_counts": dict(Counter(r["enforcement_level"] for r in out)), "implementation_counts": dict(Counter(r["implementation_status"] for r in out)), "tracked_files": len(rows), "coverage_category_counts": dict(Counter(x["category"] for x in rows)), "review_status_counts": dict(Counter(x["review_status"] for x in rows)), "direct_rule_source_files": len(all_sources), "source_ranges_validated": sum(len(r["sources"]) for r in out), "all_6015_tracked_paths_in_coverage": len(rows)==idx["tracked_count"] and len({x['path'] for x in rows})==len(rows), "note": "Counts are authored independent rule items, not grep hits. Historical clauses are grouped by theme. Status = Agent A initial only; protection levels to be checked by Agent C."}
    (inv / "rules-summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summ.items() if k != "note"}, ensure_ascii=False))

if __name__ == "__main__":
    main()
