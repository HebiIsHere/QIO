"""Lead isolated probes only. No source writes; no DB/service/model/install; not existing regression suite.
Subcommands: focus, migration, terminology, docs.
All mutations happen in memory on copies. docs injects only __new__ copied tree strings/synthetic text.
Import only local trusted storage constants via Python 3.12 path; no migrations applied."""
import argparse, ast, copy, csv, json, os, pathlib, re, subprocess, sys, types, tempfile, hashlib, datetime
root = pathlib.Path(__file__).resolve().parents[4]
BASE = "7ca389f0506fe84f60d8b94fe630a7404df64c25"
def git(*args): return subprocess.check_output(["git","-C",str(root),*args]).decode("utf-8")
def verify():
    assert git("rev-parse","HEAD").strip()==BASE
def out(name, doc):
    p=pathlib.Path(__file__).resolve().parent.parent/"evidence"/name
    p.write_text(json.dumps(doc,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
def focus():
    verify()
    p="frontend/src/composables/usePlanetScene.ts"
    src=(root/p).read_text(encoding="utf-8")
    def radii(t):
        m=re.search(r"const RADII: Record<CameraState, number> = \{(.*?)\};",t,re.S)
        v={k:float(x) for k,x in re.findall(r"(overview|planet|focus): ([0-9.]+)",m.group(1))}
        return m.group(0),v,v["focus"]==2.6
    orig,norm,ok=radii(src)
    m=re.search(r"const RADII: Record<CameraState, number> = \{(.*?)\};",src,re.S); mut=src[:m.start()]+orig.replace("focus: 2.6","focus: 2.25")+src[m.end():]
    _,mutvals,mutclean=radii(mut)
    files={}
    for f in git("ls-files","frontend/src","--").splitlines():
        if pathlib.PurePosixPath(f).suffix not in (".ts",".vue"): continue
        txt=(root/f).read_text(encoding="utf-8", errors="replace")
        if any(x in txt for x in ("focus = 2.25", "focus: 2.25", "direction*2.25", "方向*2.25")): files[f]=True
    out("lead-focus-injection.json",{"kind":"Lead temporary in-memory regex mutation probe; not production guard","baseline":BASE,"target_file":p,"baseline_RADII":norm,"mutated_RADII":mutvals,"baseline_focus_2p6":ok,"mutation_focus_2p25_returns_false":not mutclean,"direct_site_lines":[i for i,z in enumerate(src.splitlines(),1) if re.search(r"RADII\.focus|RADII\s*[:=]|RADII\s*=|聚焦话题：",z)][:20],"text_contains_old_2p25": "2.25" in src,"production_checker_would_detect":False,"note":"check_docs only patterns numeric test/event counts, not camera constants. This probe is Lead scripting and has not been added to production, tests, or CI."})
def migrate():
    verify()
    sys.path.insert(0,str(root/"backend/src"))
    from agent.storage.schema import MIGRATIONS, SCHEMA_VERSION, COMPENSATION_VERSION
    rows=[(int(n),[str(s) for s in stm]) for n,stm in MIGRATIONS]
    def digest(rs, upto=None):
        h=hashlib.sha256()
        for n,ss in rs:
            if upto is not None and n>upto: continue
            h.update((str(n)+"\x1f").encode())
            for s in ss: h.update(s.encode()); h.update(b"\x1e")
        return h.hexdigest()
    def checks(rs,version,comp):
        ns=[n for n,_ in rs]
        return {"hist_pre_94_same_digest":digest(rs,94)==digest(rows,94),"strict_increasing_unique":all(a<b for a,b in zip(ns,ns[1:])),"all_old_versions_present_in_order": [n for n,_ in rs if n<=94]==[n for n,_ in rows if n<=94], "max_version_94":ns[-1]==94,"schema_94":version==94,"comp_94":comp==94}
    tests={}
    for k,s in [("baseline",rows),("change_statement_25",None),("drop_1",None),("reorder_1_2",None),("append_95_legal",None),("old_number_replaced",None)]:
        if s is not None: rs=copy.deepcopy(s); version=94; comp=94
        elif k=="change_statement_25": rs=copy.deepcopy(rows); rs[24]=(rs[24][0],rs[24][1]+["-- injected"]); version=94; comp=94
        elif k=="drop_1": rs=[r for r in rows if r[0]!=1]; version=94; comp=94
        elif k=="reorder_1_2": rs=copy.deepcopy(rows); rs[0],rs[1]=rs[1],rs[0]; version=94; comp=94
        elif k=="old_number_replaced": rs=[(1,rows[1][1])]+rows[1:]; version=94; comp=94
        else: rs=copy.deepcopy(rows)+[(95,["CREATE TABLE audit_probe_only(x TEXT)"])]; version=95; comp=95
        tests[k]=checks(rs,version,comp)
    frozen_prefix={}
    test_files={"backend/tests/test_migrations_append_only_verify.py":[25],"backend/tests/test_p1_d_migration_contract.py":[43],"backend/tests/test_p2_d_migration_append_only.py":[45],"backend/tests/test_p3_d_migrations.py":[48]}
    for f,cuts in test_files.items():
        t=(root/f).read_text(encoding="utf-8")
        frozen_prefix[f]={"existing_frozen_prefix_by_static_test":cuts,"mentions_full_94":any(x in t for x in ("BASELINE_MAX = 94","BASELINE_MAX_MIGRATION = 94","BASELINE_VERSION = 94"))}
    out("lead-migration-injection.json",{"kind":"Lead copy-only in-memory validator demonstration; NOT existing regression suite","baseline":BASE,"measured_version":SCHEMA_VERSION,"measured_compensation":COMPENSATION_VERSION,"migration_count":len(rows),"numbers": [n for n,_ in rows],"checks_against_mutation": tests,"injection_semantics":"digest compares assembled normalized (int version, list[str]) against frozen baseline digest computed during this run; no database; legal append preserves baseline comparison by upto=94; positive demonstration not a claim repo has same permanent guard","existing_test_prefixes":frozen_prefix,"limitations":["not run in real pytest; no database connection/transaction/startup behavior verified","baseline-derived golden in this script is not production gate or regression test"]})
def terminology():
    verify()
    t=(root/"docs/QIO-Terminology.md").read_text(encoding="utf-8")
    s="<!-- qio-model-terms:start -->"; e="<!-- qio-model-terms:end -->"
    def state(x): return {"starts":x.count(s),"ends":x.count(e),"ordered":bool(0<=x.find(s)<x.find(e)) and x.find(s)>=0,"nonempty":bool(x[x.find(s)+len(s):x.find(e)].strip()) if x.find(s)>=0 and x.find(e)>=0 else False}
    removed=t.replace(e,"<!-- end marker removed in memory probe -->")
    prompts=(root/"backend/src/agent/prompts.py").read_text(encoding="utf-8")
    out("lead-terminology-injection.json",{"kind":"Lead in-memory text probe only; not repo guard","baseline":BASE,"unmodified":state(t),"mutated_end_marker":state(removed),"production_source_contains_exact_doc_marker_literal":("qio-model-terms:start" in prompts or "qio-model-terms:end" in prompts),"production_reader_of_marker":"none located; prompt constants remain literal Python and are not changed by this probe","limitations":"No production checker reads this doc. No model call. Probe regex not inserted in check_docs.","note":"Production check_docs is text of OTHER_DOCS only; coverage does not include Terminology. Synthetic probe does not reflect an actual repository regression gate."})
def docs():
    verify()
    docs_root=root
    find_root=docs_root/"scripts/check_docs.py"
    spec=importlib.util.spec_from_file_location("lead_probe_check_docs_not_imported",find_root) if False else None
    # Reimplement extraction paths as subprocess against copy of only scripts and checked minimal docs.
    tmp=pathlib.Path(tempfile.mkdtemp(prefix="qio-guidance-docs-probe-",dir=str(root/"docs/audits/agent-guidance-phase1/_work")))
    tests={}
    try:
        def tree(x):
            # copy only files production checker reads, not whole repo
            for rel in ["scripts/check_docs.py",".github/workflows/ci.yml","README.md","AGENTS.md","docs/status.md",*list(x["docs"])]:
                dest=x["root"]/rel; dest.parent.mkdir(parents=True,exist_ok=True); dest.write_bytes((x["src"]/rel).read_bytes())
            # Read-only hard-link mirror of tracked working files: same bytes, no data duplication. Never write through a link: edited audit targets replaced only in temp.
            for f in json.loads((root/"docs/audits/agent-guidance-phase1/_work/tracked-index.json").read_text(encoding="utf-8"))["files"]:
                rel=f["path"]; src=x["src"]/rel; dst=x["root"]/rel
                if dst.exists() or not src.is_file(): continue
                dst.parent.mkdir(parents=True,exist_ok=True); os.link(src,dst)
        def run(x):
            r=subprocess.run([sys.executable,"-B","scripts/check_docs.py"],cwd=x["root"],text=True,capture_output=True,encoding="utf-8",errors="replace",timeout=15)
            return {"exit":r.returncode,"summary":(r.stdout+r.stderr).strip()[:500]}
        other=["README.md","AGENTS.md","docs/architecture.md","docs/SETUP.md","docs/frontend-requirements.md","docs/frontend-design.md","docs/frontend-components.md","docs/release-qualification.md","docs/longterm-testing.md","docs/process-lifecycle-verification.md"]
        PATHLIKE=re.compile(r"`((?:docs|backend|frontend|scripts)/[A-Za-z0-9_./\-*]+?\.(?:md|py|ts|vue|jsonl|json|toml|ps1|yaml|yml|css))`|`(scripts/[A-Za-z0-9_./\-]+\.(?:py|ps1))`")
        base=tmp/"control"; base.mkdir(); bx={"src":root,"root":base,"docs":other}; tree(bx); tests["unmodified_same_checker_subprocess"]={"establishment":"existing checker run against isolated temp subset of exact checked docs plus only readable literal referenced targets, no install/network/CI","result":run(bx)}
        for key,old,new in [("missing_referenced_doc","docs/architecture.md","docs/does-not-exist-probe.md"),("stale_hardcoded_numbers","（2026-10-14）","999 个测试事件数"),("remove_terminology_model_end_marker","<!-- qio-model-terms:end -->","<!-- marker-removed -->"),("stale_focus_not_in_checked_docs","聚焦距离 2.25","聚焦距离 2.25"),("status_heading_three_way_not_checked","本文件与 architecture.md、README.md 的里程碑状态必须一致","本文件与 architecture.md、README.md 的里程碑状态必须一致"),("missing_setup_command",None,None)]:
            xp=tmp/key; xp.mkdir(); xx={"src":root,"root":xp,"docs":other}; tree(xx)
            def edit_doc(rel, change):
                q=xp/rel; data=change(q.read_text(encoding="utf-8")); q.unlink(); q.write_text(data,encoding="utf-8",newline="")
            if key in ("remove_terminology_model_end_marker","stale_focus_not_in_checked_docs"):
                tests[key]={"result":run(xx),"injection_in":"docs/QIO-Terminology.md (not among check_docs OTHER_DOCS)" if key=="remove_terminology_model_end_marker" else "AGENTS.md focus 2.25 already present; checker does not parse this value","effective_injection":False,"meaning":"Unchanged control run; to separately test direct synthetic inputs requires extending checker; do not mislabel same control output as negative detection"}
            elif key=="stale_hardcoded_numbers":
                edit_doc("docs/frontend-design.md", lambda t: t.replace(old,new,1)); tests[key]={"result":run(xx),"injected":"999 个测试事件数 in checked doc"}
            elif key=="missing_referenced_doc":
                edit_doc("docs/frontend-design.md", lambda t: t.replace("`"+old+"`","`"+new+"`",1)); tests[key]={"result":run(xx),"injected":"inline path ref to missing doc"}
            elif key=="missing_setup_command":
                edit_doc("docs/SETUP.md", lambda t: t.replace("python scripts/check_docs.py --selftest","python scripts/check_docs-does-not-exist-probe.py --selftest") if "python scripts/check_docs.py --selftest" in t else t.replace("python scripts/check_docs.py","python scripts/check_docs-does-not-exist-probe.py")); tests[key]={"result":run(xx),"injected":"renamed setup mention only; all remaining checks may fail"}
            else:
                tests[key]={"result":run(xx),"injected":"text only; no status line/table mutated in this simple probe","meaning":"Static source read confirms checker does not parse README/architecture **Status:** fields; this is NOT proof a targeted accepted-state mismatch survives the test"}
    finally:
        # only this script-created exact temp dir under audit root; verify before delete
        import shutil
        assert tmp.parent == root/"docs/audits/agent-guidance-phase1/_work" and tmp.name.startswith("qio-guidance-docs-probe-")
        shutil.rmtree(tmp)
    out("lead-docs-injection.json",{"kind":"Lead isolated temporary copies using existing check_docs subprocess; no install, no CI, no tracked-doc mutation","baseline":BASE,"probe_root":"Removed after run; only single audit _work dir created by this script","results":tests,"interpretation":"exit!=0 for failed-checker cases is expected detection; same-control exit=0 for unstipulated direct value or out-of-scope marker is no-detect evidence","limitations":"Negative injection on current passed text may yield multiple errors; we claim only observed exit, not which line unless logged; no edit to production checker. Header extraction differs ONLY in format? same script exactly."})
if __name__=="__main__":
    verify()
    if sys.argv[1]=="focus": focus()
    elif sys.argv[1]=="migration": migrate()
    elif sys.argv[1]=="terminology": terminology()
    elif sys.argv[1]=="docs": docs()
    else: raise SystemExit("unknown probe")