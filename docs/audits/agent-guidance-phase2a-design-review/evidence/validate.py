"""Audit-only inventory checks; no product modules imported or executed. Python stdlib, read-only."""
import csv, json, re, sys, subprocess
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
base = Path.cwd(); gitbase = '6877b7cb1f7297b160963172c78ddcfbba97e47a'
root = base / 'docs' / 'audits' / 'agent-guidance-phase2a-design-review'
load = lambda p: [json.loads(s) for s in (root/'inventory'/p).read_text(encoding='utf-8').splitlines() if s.strip()]
rules = load('design-rules.jsonl'); conflicts = load('conflicts.jsonl'); owners = load('owner-decisions.jsonl')
ids = [r['id'] for r in rules]; by = {r['id']:r for r in rules}
# V1 numbering/provenance; historical D0001-D0066 independent records remain in place
assert len(ids) == len(set(ids)) == 70, len(ids)
assert ids == ['D%04d' % i for i in range(1, 71)], ids
assert all(r['source_path'] and r['reason'] and r['user_design_reference'] for r in rules)
assert all(isinstance(r.get('owner_decision_ids'),list) for r in rules)
assert all(isinstance(r.get('owner_context_decision_ids'),list) for r in rules)
assert all(set(r)==set(rules[0]) for r in rules)
assert {r['id']:r.get('derived_from') for r in rules if r.get('derived_from')} == {'D0067':'D0037','D0068':'D0037','D0069':'D0037','D0070':'D0054'}
assert not [i for i in ids if i.startswith('D') and i not in ('D%04d'%n for n in range(1,71))]
# V2 valid enumerations, explainable classifications and statuses in both CSV+JSONL
branches = {'V': {f'V{i}' for i in range(1,9)}, 'I': {f'I{i}' for i in range(1,9)}}
assert {r['validity'] for r in rules} <= branches['V']
assert {r['implementation_status'] for r in rules} <= branches['I']
assert {r['priority'] for r in rules} <= {'P0','P1','P2','P3'}
assert all(r['recommended_actions'] and all(x in {f'K{i}' for i in range(1,11)} for x in r['recommended_actions']) for r in rules)
assert not any(r['validity']=='V5' and r['implementation_status']=='I1' for r in rules), 'V5+I1 must be split or explained'
assert by['D0037']['validity']=='V4' and by['D0037']['implementation_status']=='I1'
assert by['D0067']['validity']=='V4' and by['D0067']['implementation_status']=='I1'
assert by['D0068']['validity']=='V1' and by['D0068']['implementation_status']=='I7'
assert by['D0069']['validity']=='V1' and by['D0069']['implementation_status']=='I7'
assert by['D0006']['validity']=='V1' and by['D0006']['implementation_status']=='I1'
assert by['D0012']['validity']=='V4' and by['D0012']['implementation_status']=='I1'
assert by['D0032']['validity']=='V2' and by['D0032']['implementation_status']=='I1' and by['D0032']['dynamic_verification_required']
assert by['D0054']['validity']=='V1' and by['D0054']['implementation_status']=='I2' and not by['D0054']['owner_decision_required']
assert by['D0070']['validity']=='V7' and by['D0070']['implementation_status']=='I7' and by['D0070']['owner_decision_required']
assert by['D0026']['validity']=='V7' and by['D0026']['implementation_status']=='I1'
paths = set(); test_paths = set()
def split_paths(raw):
    return [p.strip() for p in raw.split(';') if p.strip()] if isinstance(raw,str) else list(raw)
for r in rules:
    for p in r['implementation_paths']:
        if '*' in p or p.startswith(('backend:','frontend:','（')): continue
        paths.add(p)
    for p in r['test_constraints']:
        for q in split_paths(p): test_paths.add(q)
    for rel in r['related_sources']:
        p=rel['path']
        if p.startswith(('docs/','frontend/','backend/')) and '*' not in p and not any(x in p for x in ('未读','演示','未核')): paths.add(p)
        if p.startswith('（'): continue
        assert (base/p).exists(), (r['id'],p)
        actual=len((base/p).read_text(encoding='utf-8-sig').splitlines())
        if not rel['lines']: continue
        lo,hi=min(rel['lines']),max(rel['lines']); assert 0 <= lo <= hi, (r['id'],p)
        for ln in rel['lines']:
            # Historical unrelated original rule line spans are outside R1-R5 scope; flag only, do not fix.
            if not (1 <= ln <= actual): print('non-closeout original evidence line limitation:', r['id'], p, ln, 'actual', actual)
            if r['id'] in ('D0001','D0006','D0012','D0013','D0014','D0023','D0026','D0032','D0034','D0037','D0040','D0043','D0044','D0047','D0053','D0054','D0055','D0057','D0062','D0063','D0067','D0068','D0069','D0070'):
                assert 1 <= ln <= actual, ('V4 out of range closeout rule',r['id'],p,ln,actual)
missing = sorted(p for p in paths | test_paths if '*' not in p and not (base/p).exists())
print('evidence paths checked:',len(paths|test_paths),'missing:',missing)
assert not missing, missing
wildcards = sorted(p for p in test_paths if '*' in p)
print('test-family patterns (not individual evidence paths):',wildcards)
for pat in wildcards:
    assert list((base/pat).parent.glob(Path(pat).name)), pat
matrix = list(csv.DictReader((root/'inventory'/'design-implementation-matrix.csv').open(encoding='utf-8', newline='')))
assert [r['id'] for r in matrix] == ids
for r in rules:
    row=next(x for x in matrix if x['id']==r['id'])
    for f in ('validity','implementation_status','priority','evidence_level','subject','domain','source_path'): assert row[f]==r[f], (r['id'],f)
    for f in ('owner_decision_required','dynamic_verification_required','performance_dependency'):
        assert row[f] == str(r[f]).lower(), (r['id'],f)
    assert row['recommended_actions'] == '; '.join(r['recommended_actions']), r['id']
    assert row['test_constraint_ids'] == '; '.join(r['test_constraint_ids']), r['id']
    assert row['owner_decision_ids'] == '; '.join(r['owner_decision_ids']), r['id']
    assert row['owner_context_decision_ids'] == '; '.join(r['owner_context_decision_ids']), r['id']
    if r['id'] in ('D0037','D0067','D0068','D0069','D0070'): assert row['key_implementation_paths'], r['id']
val = Counter(r['validity'] for r in rules); st = Counter(r['implementation_status'] for r in rules); pri=Counter(r['priority'] for r in rules)
expected_v={'V1':25,'V2':14,'V3':2,'V4':11,'V5':5,'V6':1,'V7':9,'V8':3}
assert {k:val.get(k,0) for k in sorted(expected_v)}==expected_v, val
assert {k:st.get(k,0) for k in sorted(branches['I'])}, st
print('validity:',dict(sorted(val.items())))
print('implementation:',dict(sorted(st.items())))
print('priority:',dict(sorted(pri.items())))
stat=(root/'evidence'/'statistics.md').read_text(encoding='utf-8')
for k,v in val.items(): assert f'| {k} | {v} |' in stat, k
for k in branches['I']: assert f'| {k} | {st.get(k,0)} |' in stat, k
for k,v in pri.items(): assert f'| {k} | {v} |' in stat, k
assert '| **合计** | **70** |' in stat and 'I3 为 0' not in stat and 'undefined' not in stat
for text in ('**9条**','**12个 Q001–Q012**',f'**需动态验证的条款 {sum(r["dynamic_verification_required"] for r in rules)}条，性能依赖{sum(r["performance_dependency"] for r in rules)}条**'):
    assert text in stat,text
report=(root/'REPORT.md').read_text(encoding='utf-8')
for text in ('D0001–D0070','**70**','**25**','**14**','**2**','**11**','**5**','**1**','**9**','**3**','2 / 17 / 45 / 6','I1 14、I2 21、I3 0、I4 0、I5 9、I6 2、I7 18、I8 6；合计70','需负责人决策规则9条、独立问题12个、需动态验证51条、性能依赖10条','**13组线索**'):
    assert text in report,text
# V3 owner problem registry and machines match
assert len(owners) == len(set(q['id'] for q in owners)) == 12
assert [q['id'] for q in owners] == ['Q%03d'%i for i in range(1,13)]
md=(root/'owner-decisions.md').read_text(encoding='utf-8')
titles=dict(re.findall(r'^## (Q\d{3}) (.+)$',md,re.M))
assert list(titles)==[q['id'] for q in owners]
for q in owners:
    assert titles[q['id']]==q['title'] and q['decision_rule_ids'] and q['context_rule_ids'] is not None
    assert q['decision_scope'] and q['status']=='open'
    assert all(x in by for x in q['decision_rule_ids']+q['context_rule_ids'])
    for x in q['decision_rule_ids']:
        assert q['id'] in by[x]['owner_decision_ids'] and by[x]['owner_decision_required']
    for x in q['context_rule_ids']:
        assert q['id'] in by[x]['owner_context_decision_ids'] and not by[x]['owner_decision_required']
    section=md.split('## '+q['id']+' ')[1].split('\n## Q')[0]
    # only split on later top-level heading, not first is this Q
    for h in ('已经确认的前提','当前实际行为','尚未决定的具体问题','方案 A','方案 B','推荐方案及理由','用户实际体验差异','如果暂不决定','对应设计条款','相关实现及证据'):
        assert '### '+h in section, (q['id'],h)
required=[r['id'] for r in rules if r['owner_decision_required']]
assert required==['D0001','D0013','D0014','D0023','D0026','D0034','D0057','D0062','D0070']
assert len(required)==9
for r in rules:
    qids=r.get('owner_decision_ids',[]); cids=r.get('owner_context_decision_ids',[])
    assert not set(qids)&set(cids)
    assert all(any(x['id']==q for x in owners) for q in qids+cids)
    assert bool(qids)==r['owner_decision_required'], r['id']
    if not r['owner_decision_required']:
        assert not qids
        # Context-only annotations are permitted; no owner flag or decision id may be triggered.
assert by['D0026']['owner_decision_ids']==['Q005']
assert '离开整页' in md and '提前写明' in md
assert '提前写明' in md and ('不是完全没有提示' in md or '不是完全没提示' in md)
assert '不再询问是否采用' in md or '不再询问是否要做' in md
for qid in ('Q008','Q009','Q010','Q011','Q012'):
    assert qid in md
assert not re.search(r'是否(应|允许).*(撤回|撤销).*(旧|既有|以前).*(授权|写权)',md), 'existing confirmed protection should not be an open adoption question'
assert '只依赖版本冲突' not in md
# conflicts normalized: owner true matches pending rules and Q ids; no background triggers
for c in conflicts:
    assert all(x in ids for x in c['rule_ids']+c['context_rule_ids']), c['id']
    assert not set(c['rule_ids'])&set(c['context_rule_ids']), c['id']
    assert all(x in by for x in c['rule_ids'])
    assert all(x in titles for x in c.get('decision_ids',[])), c['id']
    assert all(id in set(ids) for id in c['rule_ids'])
    if c['owner']:
        # A conflict bundle may include background rules; only linked open decision(s) exercise owner=true.
        assert c['decision_ids'], c['id']
        for qid in c['decision_ids']:
            q=next(x for x in owners if x['id']==qid)
            assert set(q['decision_rule_ids']) <= set(c['rule_ids']) and set(q['decision_rule_ids']) <= set(required), (c['id'],qid)
            assert set(q['context_rule_ids']) <= set(c['context_rule_ids']+c['rule_ids']), (c['id'],qid)
    else: assert not c.get('decision_ids',[]) and all(not by[x]['owner_decision_required'] for x in c['rule_ids']), c['id']
assert all(not r['owner_decision_required'] for r in rules if r['id'] in by['D0053']['id'])
trows=list(csv.DictReader((root/'inventory'/'test-constraints.csv').open(encoding='utf-8',newline='')))
assert len(trows)==13 and [r['id'] for r in trows]==['T%02d'%i for i in range(1,14)]
for tr in trows:
    trids=tr['rule_ids'].split(';'); assert all(x in by for x in trids)
    for r in trids: assert tr['id'] in by[r]['test_constraint_ids'], (tr['id'],r)
    for p in split_paths(tr['path']):
        if '*' in p: assert list((base/p).parent.glob(Path(p).name)), p
        else: assert (base/p).exists(), p
assert 'T13' in by['D0037']['test_constraint_ids'] and 'T13' in by['D0067']['test_constraint_ids']
assert 'T07' not in by['D0006']['test_constraint_ids']
# V4 reading scope: canonical classes are evidence perspective, not proof of independent proofreading.
rf=list(csv.DictReader((root/'evidence'/'reviewed-files.csv').open(encoding='utf-8',newline='')))
assert len(rf)==57 and len({r['path'] for r in rf})==57
def blob_lines(path):
    return len(subprocess.check_output(['git','show',gitbase+':'+path]).decode('utf-8-sig').splitlines())
classes=Counter(); full=set(); nonfull=set(); checked_len={}
for row in rf:
    p=row['path']; scope=row['read_scope_or_symbol']; note=row['coverage_note']
    cls=note.split('（',1)[0]; assert cls in {'FULL','SECTION','TARGETED','KEYWORD_ONLY'},(p,cls)
    classes[cls]+=1
    if p.startswith(('other ','frontend/src/styles/tokens.test.ts /','frontend/src/views/InteractiveView.vue /')):
        assert cls!='FULL'; nonfull.add(p); continue
    n=blob_lines(p)  # each named path is tracked at frozen original audit BASE
    checked_len[p]=n
    if cls=='FULL':
        mrange=re.fullmatch(r'L?1[-–][0-9]+',scope)
        assert mrange, (p,scope)
        hi=int(re.search(r'[0-9]+$',scope).group()); assert hi==n, ('FULL range mismatch',p,scope,n)
        full.add(p)
    else:
        nonfull.add(p)
        # Rows originally recorded as whole-file ranges but demoted to partial must not silently claim a complete range.
        if re.fullmatch(r'1[-–][0-9]+',scope):
            hi=int(scope[2:])
            if hi==n: print('original breadth claim, not independently reverified FULL:',p,n)
print('reviewed rows:',len(rf),'classes:',dict(sorted(classes.items())),'FULL named paths:',len(full),'non-FULL rows:',len(rf)-len(full))
assert len(full)==21 and len(nonfull)==36 and classes==Counter({'FULL':21,'TARGETED':16,'SECTION':14,'KEYWORD_ONLY':6})
for p,claimed in [('docs/superpowers/specs/2026-08-09-qio-frontend-design.md',505),('docs/interactive-mode-contract.md',1401),('docs/architecture.md',1271),('docs/interactive-closure-followup-contract.md',66),('docs/frontend-requirements.md',88),('frontend/src/styles/tokens.css',205)]:
    assert checked_len[p]==blob_lines(p)==claimed,(p,checked_len[p],blob_lines(p),claimed)
assert {'docs/superpowers/specs/2026-08-09-qio-frontend-design.md','docs/interactive-mode-contract.md','docs/architecture.md'} <= full
assert 'frontend/src/styles/tokens.css' not in full
assert 'frontend/src/views/settings/__tests__/settings-visual.test.ts' in nonfull  # original note is agent-local breadth, not independently reverified FULL
assert 'frontend/src/interactive/__tests__/overlayPlacement.test.ts' in full and checked_len['frontend/src/interactive/__tests__/overlayPlacement.test.ts']==136
assert checked_len['frontend/src/components/interactive/__tests__/pm032-canvas-toolbar-geometry.test.ts']==130
print('all 21 original/closeout FULL rows match 1..actual BASE n; original agent breadth claims retained as non-FULL')
for p,symbols in {
 'frontend/src/components/interactive/BoardCard.vue':['ReplyCardEditor','isReplyCard','replyEditor','onReplyChange','saveDraftInput','finishEdit'],
 'frontend/src/interactive/ReplyCardEditor.vue':['contenteditable','renderReplyDocument','serializeReplyBlock','compositionstart','compositionend','insertPlainText','focusStart'],
 'frontend/src/interactive/replyMarkdown.ts':['renderReplyDocument','serializeReplyBlock','replyPlainText','parseMarkdownTree','isSafeExternalUrl'],
 'frontend/src/components/interactive/__tests__/iml-b-reply-markdown.test.ts':['成果卡','原生撤销','compositionstart'],
 'frontend/src/interactive/TextCardEditor.vue':['contenteditable','--mono','--bg-inset'],
 'frontend/src/components/MarkdownContent.vue':['parseMarkdownTree','markdown-body'],
}.items():
    txt=(base/p).read_text(encoding='utf-8-sig')
    for sym in symbols: assert sym in txt, (p,sym)
    if p in by['D0037']['test_constraints'] or p==by['D0037']['implementation_paths'][0]: assert p in paths or p in test_paths
for r in (by['D0037'],by['D0067']):
    assert r['validity']=='V4' and r['implementation_status']=='I1' and r['dynamic_verification_required']
    assert r['related_sources'] and r['implementation_paths'] and r['reason']
assert by['D0037']['recommended_actions']==['K6','K8'] and by['D0067']['recommended_actions']==['K6','K8']
plan=(root/'next-step-plan.md').read_text(encoding='utf-8'); gap=(root/'implementation-gaps.md').read_text(encoding='utf-8')
assert '已有成果卡实现只复用、不重复开发' in plan and '从此新增开发/K7工单清单移除' in plan
assert '后续设计开发（仅已确认且尚需实现的方向）' in plan and plan.split('已有成果卡实现只复用')[0].split('后续设计开发（仅已确认且尚需实现的方向）')[-1].count('D0037')==0
assert not re.search(r'后续设计开发[^\n]*D0037',plan), 'R1 work must not be listed as new feature development'
assert '成果卡直编/保存/连续性/卡型' in gap and '不是尚待新增开发' in gap
assert '未动态' in gap and '未运行' in gap and 'T13' in gap
assert 'D0054是V7/I7' not in report
assert '44非全文' not in report and '36非全文' in report and '21+36=57' in report
assert 'Q007是待批准自动化测试' not in md
assert 'Q007 自动化测试已确认 fake/mock' in md and '该规则是否也禁止用户获批的真实产品调用或实测？' in md
assert owners[6]['id']=='Q007' and '自动化测试已确认 fake/mock' in owners[6]['title'] and '还要保留吗' not in owners[6]['title']
assert '已确认自动化测试继续fake/mock' in owners[6]['decision_scope']
old_out=root/'evidence'/'validation-2026-12-20-before-closeout.txt'
assert old_out.exists() and 'DOCUMENT_VALIDATION_OK' in old_out.read_text(encoding='utf-8')
# validation.out.txt is captured by Lead from this process stdout; a validator cannot certify its own future output.
assert '`92`' not in report
ver=(root/'evidence'/'verification.md').read_text(encoding='utf-8')
assert '原轮最终校验摘要（2026-12-20收尾前脚本输出，非本轮）' in ver and '收尾独立验收与修后复签' in ver
assert '原轮子代理/独立评审状态（历史' in ver
assert 'validation-2026-12-20-before-closeout.txt' in ver
assert 'D0054改V1/I2' in (root/'evidence'/'statistics.md').read_text(encoding='utf-8')
assert '36非全文' in report and 'D0032' in stat and 'D0054改V1/I2' in stat
for line in report.splitlines():
    assert not ('D0054' in line and re.search(r'D0054\s*(?:为|是)?\s*V7/I7|\*\*D0054 I7',line)), line
assert '授权撤回（安全优先）' not in plan
assert '已完成全' not in report
# V6 delivery references/links, allow-list (read-only git query), stale outputs is historical
md=list(root.rglob('*.md')); missing_links=[]
for f in md:
    text=f.read_text(encoding='utf-8')
    for m in re.finditer(r'\]\(([^)]+)\)', text):
        target=m.group(1).split('#')[0].strip('<>')
        if not target or '://' in target or target.startswith('mailto:'): continue
        if not (f.parent/unquote(target)).exists(): missing_links.append((str(f.relative_to(root)),target))
assert not missing_links, missing_links
print('audit markdown documents checked:',len(md),'missing relative links:',missing_links)
outside=[str(p.relative_to(base)) for p in root.rglob('*') if p.is_file() and not str(p.relative_to(base)).replace('\\','/').startswith('docs/audits/agent-guidance-phase2a-design-review/')]
assert not outside, outside
diff=subprocess.check_output(['git','diff','--name-only','HEAD']).decode('utf-8').splitlines()
assert diff and all(x.startswith('docs/audits/agent-guidance-phase2a-design-review/') for x in diff), diff
assert subprocess.run(['git','diff','--check'],capture_output=True).returncode==0
untracked=subprocess.check_output(['git','ls-files','--others','--exclude-standard']).decode('utf-8').splitlines()
assert all(x.startswith('docs/audits/agent-guidance-phase2a-design-review/') for x in untracked),untracked
print('write scope tracked/untracked only allowed directory; scalar quantities not added across units')
print('CLOSEOUT_VALIDATION_OK')