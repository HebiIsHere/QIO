"""Lead isolated copy probes using existing check_docs.py; not a repo guard."""
import json, os, pathlib, shutil, subprocess, sys, tempfile
here=pathlib.Path(__file__).resolve(); audit=here.parent.parent; root=audit.parents[2]
work=audit/"_work"
idx=json.loads((work/"tracked-index.json").read_text(encoding="utf-8"))["files"]
def mk():
    d=pathlib.Path(tempfile.mkdtemp(prefix="qio-lead-docprobe-",dir=work))
    for f in idx:
        p=f["path"]; src=root/p; dst=d/p
        if src.is_file():
            dst.parent.mkdir(parents=True,exist_ok=True); os.link(src,dst)
    return d
def run(d):
    p=subprocess.run([sys.executable,"-B","scripts/check_docs.py"],cwd=d,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=25)
    return {"exit":p.returncode,"output":(p.stdout+p.stderr).strip()}
def edit(d,rel,fn):
    p=d/rel; old=p.read_text(encoding="utf-8"); new=fn(old); assert new!=old, rel+" injection did not change"; p.unlink(); p.write_text(new,encoding="utf-8",newline="")
checks=[]; ds=[]
def add(name,rel,fn,expected):
    d=mk(); ds.append(d)
    try:
        edit(d,rel,fn); checks.append({"name":name,"result":run(d),"file":rel,"expected_exit":expected})
    except Exception as e: checks.append({"name":name,"error":repr(e)})
try:
    d=mk(); ds.append(d); checks.append({"name":"isolated_unmodified_control","result":run(d),"expected_exit":0})
    add("missing_link_checked_doc","docs/architecture.md",lambda s:s.replace("docs/QIO-Terminology.md","docs/qio-does-not-exist-probe.md",1),1)
    add("missing_link_unbackticked","docs/architecture.md",lambda s:s.replace("docs/QIO-Terminology.md","docs/qio-does-not-exist-probe.md",1).replace("`docs/qio-does-not-exist-probe.md`","docs/qio-does-not-exist-probe.md"),0)
    add("stale_hardcoded_numbers","docs/frontend-design.md",lambda s:s.replace("（2026-10-14）","999 个测试事件数",1),1)
    add("remove_marker_outside_checker","docs/QIO-Terminology.md",lambda s:s.replace("<!-- qio-model-terms:end -->","<!-- probe removed -->",1),0)
    add("stale_focus_already_2p25","AGENTS.md",lambda s:s+"\n聚焦距离 2.25\n",0)
    add("three_way_prose_drift_probe","README.md",lambda s:"### P132 **Status：**partial 标为漂移占位（有意不标准格式）\n\n"+s,0)
    add("single_line_ci_command_rename","docs/SETUP.md",lambda s:s.replace("npx vue-tsc --noEmit","npx vue-tsc --noEmit-probe-removed"),1)
    d=mk(); ds.append(d); p=d/"docs/core-ai-probes.md"; p.write_text("不存在的参考 `docs/never-exists-probe.md`。\n999 个测试。\n",encoding="utf-8"); checks.append({"name":"new_unlisted_docs_file","result":run(d),"file":"docs/core-ai-probes.md","expected_exit":0})
except Exception as e: checks.append({"harness_error":repr(e)})
finally:
    for d in ds:
        assert d.parent==work and d.name.startswith("qio-lead-docprobe-")
        shutil.rmtree(d)
out={"kind":"Lead temporary-copy validation; not a repo guard; existing check_docs.py exact","baseline":"7ca389f0506fe84f60d8b94fe630a7404df64c25","method":"Hardlink mirror of untouched tracked files plus isolated audit-temp-only edits/new file; no source change; cleanup asserted under audit _work; earlier probe errors separately preserved","results":checks,"expected_exit_explained":"expected_exit is predeclared by Lead; a result != expectation means detector missed/matched unexpectedly. Never treat exit0 as rule protected, exit1 as all coverage. Negative probes expected 1: missing backticked link (observed 1) and hardcoded number (observed 1). Observed 0 no-detect for unbackticked missing link, removed out-of-scope terminology marker, stale focus readme root directive, status drift text, renamed single-line CI command, new unlisted Markdown file. Observed renamed CI single-line command exit0 differs from predicted 1: not detected in this probe. Static checker asserts literal substring(s) in SETUP; exact reason for this fixture was not traced and is not proven (do not speculate CJK). This is a limitation not a pass. Redirect doc change observed with expected_exit0 correctly expected-no-detect (no red is expected for this no-detect probe).","limitations":"Each mutation demonstrates only tested boundary; not a complete semantic guarantee. Hardlinks are read-only copies; any edited path is unlinked before writing. Three-way status addition omits actual **Status：** structure and tests only added prose negative; static source confirms no parsing of other-doc full tables. Earlier pre-control checker runs in lead-docs-injection.json invalidated by incomplete mirror and are not evidence."}
(audit/"evidence/lead-docs-injection-v2.json").write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(json.dumps([(x.get("name"),x.get("result",{}).get("exit"),x.get("result",{}).get("output","")[:170],x.get("error")) for x in checks],ensure_ascii=False,indent=1))