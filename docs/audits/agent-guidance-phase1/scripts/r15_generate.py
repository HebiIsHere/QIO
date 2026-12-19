"""QIO R1-R5 canonical audit generator; only reads seed/frozen Git, writes audit tree. Review only."""
from __future__ import annotations
import argparse, collections, csv, hashlib, io, json, pathlib, subprocess
A=pathlib.Path(__file__).resolve().parent.parent
BASE='7ca389f0506fe84f60d8b94fe630a7404df64c25'
PH1='bc26e017d5438689d89f1f99f6cfec21906e870b'
VALID=('active','superseded','obsolete','temporary','conflicting','uncertain')
ENF=('E3','E2','E1','E0','U','NA')
FEAS=('full','partial','judgment','unknown','not_applicable')
def dump(o): return json.dumps(o,ensure_ascii=False,separators=(',',':'))
def csvtext(rows,fields):
    rows=[r if isinstance(r,dict) else dict(zip(fields,r)) for r in rows]
    b=io.StringIO(newline=''); w=csv.DictWriter(b,fieldnames=fields,extrasaction='ignore'); w.writeheader(); w.writerows(rows)
    return b.getvalue().replace('\r\n','\n')
def cnt(names,rr,k=None):
    return {v:sum(1 for r in rr if (r['validity']==v if k is None else r[k]==v)) for v in names}
def load():
    return json.loads((A/'scripts/rules_revision_seed.json').read_text(encoding='utf-8'))
def validate(rows,repo):
    by={r['rule_id']:r for r in rows}; assert len(by)==len(rows)
    for r in rows:
        rt=r['record_type']; assert rt in ('rule','group','alias')
        assert r['count_as_independent_rule'] is (rt=='rule')
        if rt=='group':
            assert r.get('children') and not r.get('parent_rule_id'),r['rule_id']
            assert all(by[c]['parent_rule_id']==r['rule_id'] and by[c]['record_type']=='rule' for c in r['children'])
        elif rt=='rule':
            assert r['validity'] in VALID and r['enforcement_level'] in ENF and r['automation_feasibility'] in FEAS
            assert r.get('enforcement_mechanism') and len(r.get('assessment_basis',''))>=10 and r.get('validity_basis'),r['rule_id']
            assert isinstance(r['related_tests'],list)
            if r.get('parent_rule_id'):
                assert r['parent_rule_id'] in by and by[r['parent_rule_id']]['record_type']=='group',r['rule_id']
                assert r['rule_id'] in by[r['parent_rule_id']]['children'],r['rule_id']
            if r['validity'] in ('superseded','obsolete'):
                assert r['enforcement_level']=='NA' and r['automation_feasibility']=='not_applicable' and r['test_state']=='not_applicable'
            elif r['validity']=='active':
                assert r['enforcement_level'] in ('E0','E1','E2','E3','U') and r['automation_feasibility'] in ('full','partial','judgment','unknown')
            else: assert r['recommended_action']=='investigate'
        for s in ([] if rt=='group' else r['sources']):
            p=s['path']; assert not p.startswith('/') and ':' not in p,(r['rule_id'],p)
            raw=subprocess.check_output(['git','-C',str(repo),'show',BASE+':'+p]).decode('utf-8').splitlines()
            assert 1<=s['line_start']<=s['line_end']<=len(raw),(r['rule_id'],p,s,len(raw))
        for t in (r['related_tests'] if rt=='rule' else []):
            assert not t.startswith('/') and (repo/t).is_file(),(r['rule_id'],t)
        if rt=='rule':
            assert isinstance(r['related_tests'],list)
            for ae in r.get('assertion_evidence',[]):
                assert ae['path'] in r['related_tests'],(r['rule_id'],ae['path'])
                assert ae['inspected_commit']==BASE and ae['execution']=='static_read_not_run',r['rule_id']
                raw_ae=subprocess.check_output(['git','-C',str(repo),'show',BASE+':'+ae['path']]).decode('utf-8').splitlines()
                assert 1<=ae['line_start']<=ae['line_end']<=len(raw_ae),(r['rule_id'],ae)
                assert ae['verified_behavior'].strip(),r['rule_id']
    for r in rows:
        seen=[]; x=r
        while x.get('parent_rule_id'):
            assert x['parent_rule_id'] not in seen; seen.append(x['parent_rule_id']); x=by[x['parent_rule_id']]
            assert len(seen)<20
        if r['record_type']=='alias': assert r['merged_into'] in by and by[r['merged_into']]['record_type']=='rule' and not by[r['merged_into']].get('parent_rule_id')
    return by
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--check',action='store_true'); ap.add_argument('--repo-root',default=str(A.parents[2])); args=ap.parse_args()
    repo=pathlib.Path(args.repo_root).resolve()
    seed=load(); rows=seed['rules']; by=validate(rows,repo)
    rules=[r for r in rows if r['record_type']=='rule']; active=[r for r in rules if r['validity']=='active']
    oldrr=[json.loads(l) for l in subprocess.check_output(['git','-C',str(repo),'show',PH1+':docs/audits/agent-guidance-phase1/inventory/rules.jsonl']).decode('utf-8').splitlines() if l.strip()]
    oldids={r['rule_id'] for r in oldrr}; assert len(oldrr)==66 and oldids<=set(by)
    newrules=[r['rule_id'] for r in rules if r['rule_id'].startswith('R0') and '-' not in r['rule_id'] and int(r['rule_id'][1:])>66]
    screen=[json.loads(l) for l in (A/'evidence/contract-screening.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
    assert len(screen)==len({s['path'] for s in screen})==233
    smap={s['path']:s for s in screen}; assert all(s['decision'] and s['rationale'] and s['rule_ids'] is not None for s in screen)
    # evolve inventory columns without destroying original line/format fields
    text=subprocess.check_output(['git','-C',str(repo),'show',PH1+':docs/audits/agent-guidance-phase1/inventory/file-coverage.csv']).decode('utf-8')
    fc=list(csv.DictReader(text.splitlines())); assert len(fc)==6015 and len({x['path'] for x in fc})==6015
    docs=[d for d in fc if d['extension']=='.md']; assert len(docs)==492
    for d in docs:
        s=smap.get(d['path']); assert s or d['review_status'] not in ('indexed-not-reviewed',),d['path']
        d['prior_status_phase1v1']=d['review_status']; d['purpose_category_phase2']=d['purpose']
        if s:
            d['purpose']=s['purpose']; d['review_status']=s['decision']; d['screening_rationale']=s['rationale']; d['stage2_read_scope']=s['stage2_read']
            d['validity']=s['document_status']  # current screening overlay; historical coverage_validity remains untouched below
    # S3: restore original 15+ document statistics/status from PH1 via Git; current screening overlays only current fields.
    orig_text=subprocess.check_output(['git','-C',str(repo),'show',PH1+':docs/audits/agent-guidance-phase1/inventory/documents.csv']).decode('utf-8-sig')
    original_documents=list(csv.DictReader(orig_text.splitlines()))
    assert len(original_documents)==492 and len({o['path'] for o in original_documents})==492
    original_by_path={o['path']:o for o in original_documents}
    assert {d['path'] for d in docs}==set(original_by_path)
    current_doc_fields=list(dict.fromkeys(k for d in docs for k in d))
    restored_documents=[]
    for current in docs:
        old=original_by_path[current['path']]
        merged=dict(old)
        merged.update({k:v for k,v in current.items() if v not in (None,'')})
        restored_documents.append(merged)
    docs=restored_documents
    docs_fields=list(dict.fromkeys(list(original_documents[0].keys())+current_doc_fields))
    assert sum(int(d['git_blob_bytes']) for d in docs)==8292930
    for x in fc:
        s=smap.get(x['path'])
        if s:
            x['prior_review_status_phase1v1']=x['review_status']; x['review_status']=s['decision']; x['purpose']=s['purpose']; x['validity']=s['document_status']
            x['screening_rationale']=s['rationale']; x['stage2_read_scope']=s['stage2_read']
    # Update rule ids for source docs and any other tracked file actually cited (rule refs include parent groups)
    sr=collections.defaultdict(set)
    for r in rows:
        for s in r.get('sources',[]): sr[s['path']].add(r['rule_id'])
    for x in fc:
        if x['path'] in sr: x['rule_ids']=';'.join(sorted(sr[x['path']]))
    for d in docs:
        d['rule_ids']=';'.join(sorted(sr.get(d['path'],set())))
        # explicit historical-vs-current names for fields whose legacy meaning can be mistaken as current
        d['prior_review_status_phase1v1']=d.get('coverage_review_status','')
        d['prior_purpose_category_phase1v1']=d.get('purpose_category','')
    sources={s['path'] for r in rules for s in r['sources']}; actsrc={s['path'] for r in active for s in r['sources']}; newfiles={s['path'] for s in screen if s['rule_ids'].strip()}
    ranges=sum(len(r['sources']) for r in rules)
    rjsonl='\n'.join(dump(r) for r in rows)+'\n'
    fields=['rule_id','record_type','parent_rule_id','children','merged_into','count_as_independent_rule','legacy_rule_ids','category','subject','requirement','sources','source_paths','line_start','line_end','scope','audience','source_document_status','source_recommended_action','rule_recommended_action','validity','validity_basis','implementation_status','enforcement_level','automation_feasibility','test_state','enforcement_mechanism','execution_path','coverage_limits','assessment_basis','related_tests','related_code','recommended_action','reviewer','evidence','confidence','row_basis','assertion_evidence','test_state_basis','s2_evidence_triage','assessment_status','implementation_paths_from_related_code']
    rc=[]
    for r in rows:
        o=dict(r)
        for k in ('sources','source_excerpts','legacy_rule_ids','related_tests','children','assertion_evidence','implementation_paths_from_related_code'): o[k]=json.dumps(o.get(k,[]),ensure_ascii=False)
        rc.append(o)
    mf=['rule_id','parent_rule_id','record_type','validity','category','subject','enforcement_level','automation_feasibility','implementation_status','test_state','enforcement_mechanism','execution_path','assessment_basis','coverage_limits','related_tests','recommended_action','reviewer','assessment_status']
    m=[]
    for r in rules:
        o={k:r.get(k,'') for k in mf}; o['record_type']='rule'; o['related_tests']=';'.join(r.get('related_tests',[])); o['assessment_status']='lead_best_effort_pending_E_review'; m.append(o)
    lin=[]
    for r in rows:
        rid=r['rule_id']; rt=r['record_type']
        if rt=='group': lin.append([rid,rid,'group_parent_not_counted','父分组保留与子项见children；不单独计为独立规则。'])
        elif rt=='alias': lin.append([rid,r['merged_into'],'alias_not_counted','同义别名；统一规则承接多来源，不单独计独立规则。'])
        elif rid in oldids: lin.append([rid,rid,'unchanged_id_semantic_review','保留了原记录号；语义可能已经复核调整，初始等差请对照Git快照。'])
        elif r.get('parent_rule_id') in oldids: lin.append([rid,rid,'split_child_of_legacy_'+r['parent_rule_id'],'旧父号保留为group；本子项独立计数。'])
        elif r.get('parent_rule_id'):
            par=by[r['parent_rule_id']]; assert par['record_type']=='group' and rid in par['children']
            lin.append([r['parent_rule_id'],rid,'split_child_of_group_'+r['parent_rule_id'],'S1拆分：原分组父号不计独立规则；本子项独立计数并可独立失效。'])
        else:
            for o in [r['parent_rule_id']] if False else []: pass
            if r['legacy_rule_ids'] and r['legacy_rule_ids']: lin.append([rid,r['rule_id'],'merged_legacy_id_into_new_atomic_rule','R1新发现与R3原拆项同义去重；旧号保留追溯，本独立项统一计数。'])
    new_lineage_groups=[r for r in rows if r['record_type']=='group' and r['rule_id'] not in oldids]
    for g in new_lineage_groups:
        for cid in g['children']:
            lin.append([g['rule_id'],cid,'split_child_of_group_'+g['rule_id'],'S1拆分：原记录号为父分组不计独立规则；子项独立计数并可独立失效。'])
    for x in oldrr:
        rid=x['rule_id']; hits=[r for r in rows if rid in r.get('legacy_rule_ids',[]) or (r['record_type']=='group' and r['rule_id']==rid) or (r['record_type']=='alias' and r['rule_id']==rid)]
        for r in hits:
            rel='legacy_to_group_parent' if r['record_type']=='group' else ('legacy_to_alias_unified' if r['record_type']=='alias' else 'legacy_to_current_independent')
            note='旧号追溯映射；原始旧有效性/等级为历史口径，见此前快照。' if r['record_type']=='rule' else ('旧号保留为父分组；子项各自独立计数，不重复统计。' if r['record_type']=='group' else '旧号保留为别名；指向同义独立规则，不重复计数。')
            lin.append([rid,r['rule_id'],rel,note])
    # unique key per mapping should be legacy+canonical; ok if multiple same legacy to children
    ri=[]; rf=['legacy_rule_id','legacy_category','legacy_subject','initial_validity','initial_enforcement_level','final_relation','final_record_id','final_record_type','final_validity','final_enforcement_level','final_automation_feasibility','final_recommended_action']
    for o in oldrr:
        rid=o['rule_id']; targets=[r for r in rows if rid==r['rule_id'] or rid in r.get('legacy_rule_ids',[]) or (r['record_type']=='alias' and r['rule_id']==rid)]
        targets=[r for r in targets if r['record_type']!='alias' or r['rule_id']==rid]
        assert targets,rid
        for t in targets:
            ri.append([rid,o['category'],o['subject'],o['validity'],o['enforcement_level'],('alias_of_unified' if t['record_type']=='alias' else ('group_with_children' if t['record_type']=='group' else ('split_child' if '-' in t['rule_id'] and t['parent_rule_id'] in oldids else 'unchanged_id_semantic_review'))),t['rule_id'],t['record_type'],t.get('validity',''),t.get('enforcement_level',''),t.get('automation_feasibility',''),t.get('rule_recommended_action',t.get('recommended_action',''))])
    # counts and summaries
    snapshot={'commit':PH1,'rules':66,'validity':{v:sum(1 for r in oldrr if r['validity']==v) for v in VALID},'levels':{v:sum(1 for r in oldrr if r['enforcement_level']==v) for v in ('E0','E1','E2','E3','J','U')},'active_U':sum(1 for r in oldrr if r['validity']=='active' and r['enforcement_level']=='U'),'direct_source_files':22,'indexed_only_markdown':233}
    ctab={v:{e:sum(1 for r in rules if r['validity']==v and r['enforcement_level']==e) for e in ENF} for v in VALID}
    old_au=[r['rule_id'] for r in oldrr if r['validity']=='active' and r['enforcement_level']=='U']
    auto_np=[r['rule_id'] for r in active if r['automation_feasibility'] in ('full','partial') and r['enforcement_level'] not in ('E2','E3')]
    judge=[r['rule_id'] for r in active if r['automation_feasibility']=='judgment']; unk=[r['rule_id'] for r in active if r['automation_feasibility']=='unknown']
    summary={'schema':'qio-guidance-audit-R1-R5-v3','baseline':BASE,'review_start_commit':PH1,'seed_provenance':'scripts/rules_revision_seed.json = Lead integration of R1-R4 drafts (A-D artifacts incomplete); E2 round1 corrections applied; final independent signature and frozen hash in review/independent-review.md','total_records':len(rows),'record_type_counts':dict(collections.Counter(r['record_type'] for r in rows)),'independent_rules':len(rules),'group_records_not_counted':sum(1 for r in rows if r['record_type']=='group'),'alias_records_not_counted':sum(1 for r in rows if r['record_type']=='alias'),'legacy_root_ids':66,'legacy_ids_all_preserved':all(rid in by for rid in oldids),'new_independent_rules':len(newrules),'validity_counts':cnt(VALID,rules),'all_rule_enforcement_counts':cnt(ENF,rules,'enforcement_level'),'active_enforcement_counts':cnt(ENF,active,'enforcement_level'),'active_feasibility_counts':cnt(FEAS,active,'automation_feasibility'),'automation_feasibility_all_rule_counts':cnt(FEAS,rules,'automation_feasibility'),'validity_x_enforcement':ctab,'direct_rule_source_files':len(sources),'active_direct_rule_source_files':len(actsrc),'new_direct_rule_source_files':len(newfiles),'source_ranges_validated':ranges,'source_range_validation':'line ranges via frozen Git baseline 7ca389f0; audit files never rule sources','tracked_files':6015,'markdown_documents':492,'indexed_only_markdown_before':233,'indexed_only_markdown_after':sum(1 for d in docs if d['review_status']=='indexed-not-reviewed'),'screened_markdown_rows':len(screen),'screened_with_new_rules':sum(1 for s in screen if s['rule_ids'].strip()),'old_phase1v1_snapshot':snapshot,'not_directly_comparable':'新统计按拆分子规则和同义合并后独立单元；旧66条包含复合/历史父项。E0/E1/U为新证据口径，不作旧口径改善比例。','rule_level_notes':'Lead接管R2最佳可得证据评估；未执行测试。E1不等于充分保护、E2不等于全覆盖、E3=0、NA不参与有效统计。'}
    en={'schema':'qio-enforcement-summary-v3','baseline':BASE,'rules_total':len(rules),'rows':len(m),'covered_rules':len({r['rule_id'] for r in m}),'duplicate_counted_records':0,'VALIDITY':list(VALID),'ENFORCEMENT':list(ENF),'AUTOMATION_FEASIBILITY':list(FEAS),'validity_counts':summary['validity_counts'],'validity_x_enforcement':ctab,'active_enforcement_counts':summary['active_enforcement_counts'],'active_feasibility_counts':summary['active_feasibility_counts'],'all_rule_enforcement_counts':summary['all_rule_enforcement_counts'],'automation_feasible_not_fully_protected':auto_np,'must_judge_active_rule_ids':judge,'unknown_effective_rule_ids':unk,'active_U_rule_ids':[r['rule_id'] for r in active if r['enforcement_level']=='U'],'initial_active_U_reassessed':old_au,'e3_rule_ids':[r['rule_id'] for r in rules if r['enforcement_level']=='E3'],'e0_active_rule_ids':[r['rule_id'] for r in active if r['enforcement_level']=='E0'],'na_rules':[r['rule_id'] for r in rules if r['enforcement_level']=='NA'],'crosscutting_audit_topics_not_rules':['AUDIT-C6-images-shared-pool','AUDIT-C6-image-content-invalidation','AUDIT-C6-longterm-performance','AUDIT-C6-trace-preview-limits','AUDIT-C6-version-conflict-pagination'],'warning':'统计不是覆盖率。E1仅相关线索/相关实现不足以证充分保护；E2仅部分范围有实际保护；本轮未执行测试。','assessment_authority':'Lead接管R2（B异常未交付）的最佳可得证据评估；E2独立复签、冻结哈希与最终结论以review/independent-review.md为准。'}
    # human-facing definitions file to avoid long literals
    # S3: conflict attribution derived from canonical rule records (group/alias never independent)
    ind_conf=[r['rule_id'] for r in rules if r['validity']=='conflicting']
    grp_conf=[r['rule_id'] for r in rows if r['record_type']=='group' and r.get('validity')=='conflicting']
    r1_stems={r['rule_id'] for r in rules if r['rule_id'].startswith('R0') and '-' not in r['rule_id'] and int(r['rule_id'][1:])>=67}
    r1_leaf_ids=[r['rule_id'] for r in rules if r['rule_id'].split('-')[0] in r1_stems]
    summary['r1_authored_root_rule_ids']=sorted(r1_stems)
    summary['r1_authored_leaf_rule_count']=len(r1_leaf_ids)
    summary['r1_authored_leaf_rule_ids']=r1_leaf_ids
    summary['r3_old_derived_independent_count']=len(rules)-len(r1_leaf_ids)
    summary['r1_authored_records_after_s1_splits']=len([r for r in rules if r['rule_id'].split('-')[0] in {x for x in newrules}])
    summary['records_added_by_s1_splits']=sum(len(r['children'])-1 for r in rows if r['record_type']=='group' and r['rule_id'] in ('R0046','R0078'))
    summary['independent_conflicting_rule_ids']=ind_conf
    summary['conflicting_group_ids']=grp_conf
    en['independent_conflicting_rule_ids']=ind_conf
    en['conflicting_group_ids']=grp_conf
    en['definitions']=json.loads((A/'scripts/r15_definitions.json').read_text(encoding='utf-8'))
    baseline=json.loads((A/'baseline/baseline.json').read_text(encoding='utf-8'))
    baseline['schema']='qio-guidance-audit-R1-R5-baseline-v3'
    baseline['authoritative_sources']={'rules_jsonl':'inventory/rules.jsonl','rules_csv':'inventory/rules.csv','enforcement_matrix':'inventory/enforcement-matrix.csv','enforcement':'evidence/enforcement-summary.json','file_coverage':'inventory/file-coverage.csv','documents':'inventory/documents.csv','rule_lineage':'inventory/rule-lineage.csv','screening':'evidence/contract-screening.jsonl','generated_by':'scripts/r15_generate.py','generator_seed':'scripts/rules_revision_seed.json'}
    baseline['counts'].update({'tracked_files':6015,'rule_legacy_original':66,'rule_total':len(rules),'canonical_record_total':len(rows),'groups_not_counted':summary['group_records_not_counted'],'aliases_not_counted':summary['alias_records_not_counted'],'rules_validity':summary['validity_counts'],'rule_source_files_in_rules_jsonl':len(sources),'direct_rule_source_files_original_snapshot':22,'enforcement_rule_level_final':summary['all_rule_enforcement_counts'],'active_enforcement_level_final':summary['active_enforcement_counts'],'active_feasibility_final':summary['active_feasibility_counts'],'recommended_actions':dict(collections.Counter(r['recommended_action'] for r in rules)),'rules_index_rows':len(ri),'instruction_manifest_rows':22})
    for k in ('enforcement_c_rows_stage2','enforcement_c_rows','enforcement_note','instruction_manifest_note','rules_index_note','enforcement_c_primary_final'): baseline['counts'].pop(k,None)
    baseline['canonical_sources']=['../inventory/rules.jsonl','../inventory/enforcement-matrix.csv','../inventory/file-coverage.csv']
    baseline['phase1v1_snapshot']=snapshot; baseline['phase1v1_note']='bc26e017 old outputs preserved in Git, only historical marked snapshot.'
    baseline['counts']['rules_index_note']='legacy66 origin is lineage traced; initial validity/level historical not protection; final fields canonical generated.'
    baseline['counts']['instruction_manifest_note']='physical old 22 entry snapshot; new source files separately tracked.'
    baseline['baseline_source_artifacts_never_edited']=True; baseline['reviewer_status']={'independent_review':'E2 round1 corrections applied; final independent signature and frozen hash in review/independent-review.md'}
    def art(p,data):
        new=data.encode('utf-8'); pp=A/p
        if args.check: assert pp.is_file() and pp.read_bytes()==new,('generator drift/missing',p)
        else:
            pp.parent.mkdir(parents=True,exist_ok=True); pp.write_bytes(new)
    outs=[('inventory/rules.jsonl',rjsonl),('inventory/rules.csv',csvtext(rc,fields)),('inventory/enforcement-matrix.csv',csvtext(m,mf)),('inventory/rule-lineage.csv',csvtext(lin,['legacy_rule_id','canonical_rule_id','relation','note'])),('inventory/rules-summary.json',json.dumps(summary,ensure_ascii=False,indent=2)+'\n'),('evidence/enforcement-summary.json',json.dumps(en,ensure_ascii=False,indent=2)+'\n'),('baseline/rules-index.csv',csvtext(ri,rf)),('baseline/baseline.json',json.dumps(baseline,ensure_ascii=False,indent=2)+'\n'),('inventory/documents.csv',csvtext(docs,docs_fields)),('inventory/file-coverage.csv',csvtext(fc,list(dict.fromkeys([k for x in fc for k in x]))))]
    for p,data in outs: art(p,data)
    print('validity',summary['validity_counts']); print('all enforcement',summary['all_rule_enforcement_counts']); print('active enforcement',summary['active_enforcement_counts']); print('active feasibility',summary['active_feasibility_counts']); print('CHECK PASS' if args.check else 'GENERATED')
if __name__=='__main__': main()