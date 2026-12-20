"""Audit-only inventory checks; no product modules imported or executed."""
import csv, json, re, sys
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
base = Path.cwd()
root = base / 'docs' / 'audits' / 'agent-guidance-phase2a-design-review'
load = lambda p: [json.loads(s) for s in (root/'inventory'/p).read_text(encoding='utf-8').splitlines() if s.strip()]
rules = load('design-rules.jsonl'); conflicts = load('conflicts.jsonl')
ids = [r['id'] for r in rules]
assert len(ids) == len(set(ids)) == 66
assert ids == ['D%04d' % i for i in range(1, 67)]
assert all(r['source_path'] and r['reason'] and r['user_design_reference'] for r in rules)
branches = {'V': {f'V{i}' for i in range(1,9)}, 'I': {f'I{i}' for i in range(1,9)}}
assert {r['validity'] for r in rules} <= branches['V']
assert {r['implementation_status'] for r in rules} <= branches['I']
assert {r['priority'] for r in rules} <= {'P0','P1','P2','P3'}
assert all(r['recommended_actions'] and all(x in {f'K{i}' for i in range(1,11)} for x in r['recommended_actions']) for r in rules)
assert all(set(r)==set(rules[0]) for r in rules)
paths = set(); test_paths = set()
def split_paths(raw):
    return [p.strip() for p in raw.split(';') if p.strip()] if isinstance(raw, str) else list(raw)
for r in rules:
    for p in r['implementation_paths']:
        if '*' in p or p.startswith(('backend:','frontend:','（')): continue
        paths.add(p)
    for p in r['test_constraints']:
        for q in split_paths(p):
            test_paths.add(q)
    for rel in r['related_sources']:
        p=rel['path']
        if p.startswith(('docs/','frontend/','backend/')) and '*' not in p and not any(x in p for x in ('未读','演示','未核')): paths.add(p)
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
    for f in ('validity','implementation_status','priority','evidence_level'): assert row[f]==r[f]
val = Counter(r['validity'] for r in rules); st = Counter(r['implementation_status'] for r in rules); pri=Counter(r['priority'] for r in rules)
expected_v={'V1':21,'V2':14,'V3':2,'V4':7,'V5':8,'V6':1,'V7':10,'V8':3}
expected_i={'I1':11,'I2':21,'I4':0,'I5':9,'I6':2,'I7':17,'I8':6}
expected_p={'P0':1,'P1':17,'P2':42,'P3':6}
assert {k:val.get(k,0) for k in sorted(expected_v)}==expected_v, val
assert {k:st.get(k,0) for k in sorted(expected_i)}==expected_i, st
assert {k:pri.get(k,0) for k in sorted(expected_p)}==expected_p, pri
for k in ('validity','implementation_status','priority'): print(k,dict(sorted(Counter(r[k] for r in rules).items())))
stat=(root/'evidence'/'statistics.md').read_text(encoding='utf-8')
assert 'I3 为 0' in stat and 'I4 为 0' in stat and 'undefined' not in stat
trows=list(csv.DictReader((root/'inventory'/'test-constraints.csv').open(encoding='utf-8',newline='')))
assert len(trows)==12 and [r['id'] for r in trows]==['T%02d'%i for i in range(1,13)]
for c in conflicts: assert all(x in set(ids) for x in c['rule_ids']), c['id']
owners=sum(r['owner_decision_required'] for r in rules); dyn=sum(r['dynamic_verification_required'] for r in rules); perf=sum(r['performance_dependency'] for r in rules)
for zero in ('I3','I4'):
    print(zero,'=',st.get(zero,0))
print('test groups:',len(trows),'conflict records:',len(conflicts),'owner:',owners,'dynamic:',dyn,'perf:',perf)
assert (owners,dyn,perf)==(21,46,10)
md=list(root.rglob('*.md')); missing_links=[]
for f in md:
    text=f.read_text(encoding='utf-8')
    for m in re.finditer(r'\]\(([^)]+)\)', text):
        target=m.group(1).split('#')[0].strip('<>')
        if not target or '://' in target or target.startswith('mailto:'): continue
        if not (f.parent/unquote(target)).exists(): missing_links.append((str(f.relative_to(root)),target))
print('audit markdown documents checked:',len(md),'missing relative links:',missing_links)
assert not missing_links, missing_links
print('DOCUMENT_VALIDATION_OK')
