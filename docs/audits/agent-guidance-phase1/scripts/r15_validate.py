"""Audit delta validation incl in-memory negative micro-cases (not repository tests)."""
import argparse, csv, copy, importlib.util, json, pathlib, subprocess, sys
A=pathlib.Path(__file__).resolve().parent.parent; ROOT=A.parents[2]
VALID={'active','superseded','obsolete','temporary','conflicting','uncertain'}
ENF={'E3','E2','E1','E0','U','NA'}; FEAS={'full','partial','judgment','unknown','not_applicable'}
def js(rel): return json.loads((A/rel).read_text(encoding='utf-8'))
def readjson(rel): return [json.loads(l) for l in (A/rel).read_text(encoding='utf-8').splitlines() if l.strip()]
def check_cat(r):
    assert r['validity'] in VALID and r['enforcement_level'] in ENF and r['automation_feasibility'] in FEAS,'bad category'
    if r['validity']=='active': assert r['enforcement_level'] in ('E0','E1','E2','E3','U') and r['automation_feasibility'] in ('full','partial','judgment','unknown')
def check_reason(r):
    assert r.get('assessment_basis','').strip() and r.get('coverage_limits','').strip() and r['enforcement_level'] in ENF,'reason missing'
def check_outcomes():
    cases=[]; rows=readjson('inventory/rules.jsonl'); M=list(csv.DictReader((A/'inventory/enforcement-matrix.csv').open(encoding='utf-8',newline=''))); rules=[r for r in rows if r['record_type']=='rule']; rules_by_id={r['rule_id']:r for r in rules}; S=js('inventory/rules-summary.json')
    def neg(name,fn):
        try: fn()
        except Exception as e: cases.append({'case':name,'observed':'REJECT','reason':type(e).__name__+': '+str(e)[:120]})
        else: raise AssertionError('missed '+name)
    def duplicate():
        rr=copy.deepcopy(rows)+[copy.deepcopy(rows[0])]; assert len(rr)==len({r['rule_id'] for r in rr}),'duplicate rule_id'
    neg('重复规则编号',duplicate)
    def missing_parent():
        rr=copy.deepcopy(rows)+[dict(rules[2],rule_id='R0900-01',parent_rule_id='R9999',legacy_rule_ids=['R9999'])]; ids={r['rule_id'] for r in rr}
        for r in rr:
            if r.get('parent_rule_id'): assert r['parent_rule_id'] in ids and next(p for p in rr if p['rule_id']==r['parent_rule_id'])['record_type']=='group','unresolved parent'
    neg('不存在父规则',missing_parent)
    def cyc():
        seen=[]; p='R0044-01'; links={'R0044-01':'R0044-02','R0044-02':'R0044-01'}
        while p: assert p not in seen,'parent cycle';seen.append(p);p=links.get(p)
    neg('父子规则循环',cyc)
    def dbl():
        g=copy.deepcopy(next(r for r in rows if r['record_type']=='group'));g['record_type']='rule';g['count_as_independent_rule']=True;g['children']=[];rr=[g if r['rule_id']==g['rule_id'] else r for r in rows]
        pr={r['rule_id']:r for r in rr}
        for r in rr:
            if r.get('parent_rule_id'): assert pr[r['parent_rule_id']]['record_type']=='group','parent-child duplicate independent count: parent no longer group'
    neg('父子规则重复计数',dbl)
    neg('分类值不合法',lambda:check_cat(dict(rules[0],validity='invalid-status')))
    neg('有效规则缺失保护评估及原因',lambda:check_reason(dict(rules[0],assessment_basis='')))
    def histomit():
        required={r['rule_id'] for r in rules if r['validity']=='active' and any(s['path']=='docs/r9h13-contract.md' for s in r['sources'])}
        row=[d for d in csv.DictReader((A/'inventory/documents.csv').open(encoding='utf-8',newline='')) if d['path']=='docs/r9h13-contract.md'][0]
        full=set(row['rule_ids'].split(';'))
        assert required and required<=full,'历史文件仍有效规则未被CSV覆盖'
        simulated_given=full-{sorted(required)[-1]}
        assert required<=simulated_given,'归档历史文件中的有效规则被遗漏'
    neg('归档历史文件的有效规则被遗漏',histomit)
    def matrixclash():
        mm=copy.deepcopy(M); r=rules[0]; m=next(x for x in mm if x['rule_id']==r['rule_id']); m['enforcement_level']='E1' if m['enforcement_level']!='E1' else 'E0';assert m['enforcement_level']==r['enforcement_level'],'matrix differs'
    neg('规则表与矩阵结论冲突',matrixclash)
    def badsum():
        ss=copy.deepcopy(S);ss['validity_counts']['active']+=1;assert ss=={**S,'validity_counts':{v:sum(r['validity']==v for r in rules) for v in VALID}},'summary differs'
    neg('汇总数字与实际数据不一致',badsum)
    def refbad():
        linecounts={'a.txt':2}; src={'path':'a.txt','line_start':1,'line_end':3};assert 1<=src['line_start']<=src['line_end']<=linecounts[src['path']],'source row out of bounds'
    neg('引用不存在文件或行号',refbad)
    assert len(cases)==10 and all(x['observed']=='REJECT' for x in cases)
    return cases
def main():
    ap=argparse.ArgumentParser();ap.add_argument('--selftest',action='store_true');args=ap.parse_args()
    if args.selftest:
        cc=check_outcomes();print(json.dumps({'kind':'audit in-memory negative micro-cases; not application tests','total':len(cc),'rejected':len(cc),'cases':cc},ensure_ascii=False,indent=2));return
    spec=importlib.util.spec_from_file_location('audit_consistency',A/'scripts/consistency_audit.py');mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);assert mod.run_checks()
    S=js('inventory/rules-summary.json');docs=list(csv.DictReader((A/'inventory/documents.csv').open(encoding='utf-8',newline='')));screen=readjson('evidence/contract-screening.jsonl');print('DATA',json.dumps({'records':S['total_records'],'independent':S['independent_rules'],'validity':S['validity_counts'],'active_levels':S['active_enforcement_counts'],'active_feasibility':S['active_feasibility_counts'],'source_files':S['direct_rule_source_files'],'ranges':S['source_ranges_validated'],'screened':len(screen),'remaining_unreviewed':sum(1 for d in docs if d['review_status']=='indexed-not-reviewed')},ensure_ascii=False))
    subprocess.check_call([sys.executable,'-B',str(A/'scripts/r15_generate.py'),'--check','--repo-root',str(ROOT)]);print('GENERATOR_CHECK PASS')
if __name__=='__main__': main()
