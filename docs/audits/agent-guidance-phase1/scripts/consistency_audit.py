# -*- coding: utf-8 -*-
"""QIO phase-1 audit formal consistency checks (audit data only; not product tests).

Formal checks and r15_validate.py negative injection call the SAME run_checks(inputs).
Inputs are plain in-memory data. Source line counts come from frozen Git with one
`git show` per source path per load_inputs() invocation (path cache).
"""
import collections, csv, dataclasses, io, json, pathlib, subprocess

A = pathlib.Path(__file__).resolve().parent.parent
ROOT = A.parents[2]
PH1 = 'bc26e017d5438689d89f1f99f6cfec21906e870b'
BASE = '7ca389f0506fe84f60d8b94fe630a7404df64c25'
VALID = ('active', 'superseded', 'obsolete', 'temporary', 'conflicting', 'uncertain')
ENF = ('E3', 'E2', 'E1', 'E0', 'U', 'NA')
FEAS = ('full', 'partial', 'judgment', 'unknown', 'not_applicable')
ACTIONS = ('keep', 'automate_remaining_gaps', 'investigate', 'simplify', 'archive', 'keep_or_migrate', 'retain_or_migrate')
ORIGINAL_DOC_FIELDS = ('chars', 'lines', 'git_blob_bytes', 'headings', 'date_literals', 'purpose_category',
    'coverage_validity', 'coverage_review_status', 'stage_or_validity', 'stage_basis', 'automatic_load_evidence',
    'recorded_inbound_mentions', 'inbound_reference_rows', 'exact_duplicate_group_size', 'coverage_purpose')


class Reject(AssertionError):
    pass


def strict(cond, msg):
    if not cond:
        raise Reject(msg)


def parse_rule_ids(value):
    return {item.strip() for item in (value or '').split(';') if item.strip()}


def _read(rel):
    return (A / rel).read_bytes().decode('utf-8')


def _read_jsonl_text(text):
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def _git(repo, rev, path):
    return subprocess.check_output(['git', '-C', str(repo), 'show', rev + ':' + path])


@dataclasses.dataclass
class AuditInputs:
    rules: list
    matrix: list
    documents: list
    file_coverage: list
    summary: dict
    enforcement_summary: dict
    baseline: dict
    rules_csv: list
    lineage: list
    rules_index: list
    conflicts: list
    screening: list
    original_rules: list
    original_documents: list
    source_line_counts: dict
    repo_root: pathlib.Path


def load_inputs(repo_root=None):
    """Read audit data once; frozen Git used only for per-path source line counts."""
    repo = pathlib.Path(repo_root or ROOT).resolve()
    strict((repo / '.git').exists(), 'repo-root 不是 Git 工作树: ' + str(repo))
    def cvtext(text):
        return list(csv.DictReader(io.StringIO(text)))
    inputs = AuditInputs(
        rules=_read_jsonl_text(_read('inventory/rules.jsonl')),
        matrix=cvtext(_read('inventory/enforcement-matrix.csv')),
        documents=cvtext(_read('inventory/documents.csv')),
        file_coverage=cvtext(_read('inventory/file-coverage.csv')),
        summary=json.loads(_read('inventory/rules-summary.json')),
        enforcement_summary=json.loads(_read('evidence/enforcement-summary.json')),
        baseline=json.loads(_read('baseline/baseline.json')),
        rules_csv=cvtext(_read('inventory/rules.csv')),
        lineage=cvtext(_read('inventory/rule-lineage.csv')),
        rules_index=cvtext(_read('baseline/rules-index.csv')),
        conflicts=_read_jsonl_text(_read('inventory/conflicts.jsonl')),
        screening=_read_jsonl_text(_read('evidence/contract-screening.jsonl')),
        original_rules=_read_jsonl_text(_git(repo, PH1, 'docs/audits/agent-guidance-phase1/inventory/rules.jsonl').decode('utf-8')),
        original_documents=cvtext(_git(repo, PH1, 'docs/audits/agent-guidance-phase1/inventory/documents.csv').decode('utf-8-sig')),
        source_line_counts={}, repo_root=repo,
    )
    for path in sorted({s['path'] for r in inputs.rules for s in r.get('sources', [])}):
        strict(not path.startswith('/') and ':' not in path and not path.startswith('docs/audits/') and not path.startswith('_work'), '来源路径非规范或引用审查文件 '+path)
        inputs.source_line_counts[path] = len(_git(repo, BASE, path).decode('utf-8').splitlines())
    return inputs


def assert_unique_rule_ids(inp):
    ids = [r['rule_id'] for r in inp.rules]
    strict(len(ids) == len(set(ids)), '重复 rule_id: ' + str(sorted({x for x in ids if ids.count(x) > 1})))
    return True


def assert_valid_parent_child_links(inp):
    by = {r['rule_id']: r for r in inp.rules}
    for r in inp.rules:
        strict(r['record_type'] in ('rule', 'group', 'alias'), '非法记录类型 '+r['rule_id'])
        strict(r.get('count_as_independent_rule') is (r['record_type'] == 'rule'), 'count_as_independent_rule 与 record_type 不一致 '+r['rule_id'])
        if r['record_type'] == 'group':
            strict(r.get('children') and not r.get('parent_rule_id'), '分组的 children/parent 不合法 '+r['rule_id'])
            for c in r.get('children', []):
                strict(c in by and by[c].get('parent_rule_id') == r['rule_id'] and by[c]['record_type'] == 'rule', '父规则子链接缺失/子非rule: '+r['rule_id']+'->'+c)
        if r['record_type'] == 'rule' and r.get('parent_rule_id'):
            strict(r['parent_rule_id'] in by and by[r['parent_rule_id']]['record_type'] == 'group' and r['rule_id'] in by[r['parent_rule_id']]['children'], '不存在的父规则或未列入children '+r['rule_id']+' -> '+str(r.get('parent_rule_id')))
        if r['record_type'] == 'alias':
            strict(r.get('merged_into') in by and by[r['merged_into']]['record_type'] == 'rule', '别名目标不存在/不是独立规则 '+r['rule_id'])
            strict(not r.get('children'), 'alias 不应有子项计数 '+r['rule_id'])
            if r.get('parent_rule_id'):
                # alias keeps its old group provenance but is not listed in children (children are independent rule children only).
                strict(r['parent_rule_id'] in by and by[r['parent_rule_id']]['record_type'] == 'group', 'aliases 的旧父分组链接不合法 '+r['rule_id'])
    return True


def assert_no_circular_rule_groups(inp):
    by = {r['rule_id']: r for r in inp.rules}
    for r in inp.rules:
        seen = []
        x = r
        while x.get('parent_rule_id'):
            p = x['parent_rule_id']
            strict(p not in seen and p != x['rule_id'], '父子关系循环 '+r['rule_id'])
            strict(p in by, '不存在的父规则 '+str(p))
            seen.append(p)
            x = by[p]
            strict(len(seen) < 20, '父子链异常 '+r['rule_id'])
    for r in inp.rules:
        if r['record_type'] == 'alias':
            seen = []
            x = r
            while x.get('record_type') == 'alias':
                strict(x['rule_id'] not in seen and x.get('merged_into') in by, '别名链接不存在/循环 '+r['rule_id'])
                seen.append(x['rule_id'])
                x = by[x['merged_into']]
    return True


def assert_all_source_ranges_valid(inp):
    count = 0
    for r in inp.rules:
        if r['record_type'] == 'group':
            continue
        strict(isinstance(r.get('sources'), list) and r['sources'], '规则无来源 '+r['rule_id'])
        for s in r['sources']:
            p = s['path']
            strict(':' not in p and not p.startswith('/'), '来源路径非规范 '+p)
            strict(not p.startswith('_work') and not p.startswith('docs/audits/'), '不可引用审查文件作规则来源 '+p)
            strict(p in inp.source_line_counts, '来源文件不存在于冻结基线 '+p)
            strict(1 <= s['line_start'] <= s['line_end'] <= inp.source_line_counts[p], '来源行号越界或区间倒置 '+r['rule_id']+' '+p)
            count += 1
        for t in (r.get('related_tests') or []):
            strict(not t.startswith('/') and ':' not in t, '测试文件路径非规范 '+r['rule_id']+' '+str(t))
            strict(t in {x['path'] for x in inp.file_coverage}, '测试文件不存在于冻结基线覆盖索引 '+r['rule_id']+' '+str(t))
        for ae in r.get('assertion_evidence', []):
            strict(ae['path'] in (r.get('related_tests') or []), '断言证据路径未列入 related_tests '+r['rule_id'])
            strict(ae['inspected_commit'] == BASE and ae['execution'] == 'static_read_not_run', '断言证据不是冻结基线静态读取口径 '+r['rule_id'])
            strict(ae['line_start'] >= 1 and ae['line_end'] >= ae['line_start'], '断言证据行号区间非法 '+r['rule_id'])
            strict(ae['line_start'] <= ae['line_end'] <= inp.source_line_counts.get(ae['path'], 10**9), '断言证据行号越界 '+r['rule_id'])
            strict(ae.get('verified_behavior', '').strip(), '断言证据无说明 '+r['rule_id'])
    strict(count > 0, '来源区间校验数为零')
    return count


def assert_all_effective_rules_assessed(inp):
    for r in inp.rules:
        if r['record_type'] != 'rule':
            continue
        strict(r['validity'] in VALID, '非法有效性 '+r['rule_id'])
        strict(r['enforcement_level'] in ENF and r['automation_feasibility'] in FEAS, '非法分类值 '+r['rule_id'])
        strict(r.get('enforcement_mechanism') and len(r.get('coverage_limits', '').strip()) >= 8 and len(r.get('assessment_basis', '').strip()) >= 12, '有效规则缺失保护评估或具体原因 '+r['rule_id'])
        if r['validity'] in ('active', 'conflicting', 'uncertain', 'temporary'):
            strict(r['enforcement_level'] not in (None, '') and r['enforcement_mechanism'], '规则缺保护评估 '+r['rule_id'])
        if r['validity'] in ('active', 'uncertain', 'temporary'):
            strict(r['enforcement_level'] in ('E0', 'E1', 'E2', 'E3', 'U'), '活跃规则未评估 '+r['rule_id'])
        if r['validity'] in ('superseded', 'obsolete'):
            strict(r['enforcement_level'] == 'NA' and r['automation_feasibility'] == 'not_applicable', '历史不再适用须NA '+r['rule_id'])
        if r.get('recommended_action') not in ACTIONS:
            raise Reject('动作值不合法 '+r['rule_id'])
    return True


def assert_enforcement_matrix_matches_rules(inp):
    rr = [r for r in inp.rules if r['record_type'] == 'rule']
    M = inp.matrix
    strict(len(M) == len(rr), '矩阵独立规则行数不符')
    rb = {r['rule_id']: r for r in rr}
    ma = {r['rule_id']: r for r in M}
    strict(len(ma) == len(M) and set(ma) == set(rb), '矩阵与规则ID不符/重')
    for rid, r in rb.items():
        m = ma[rid]
        for k in ('enforcement_level', 'automation_feasibility', 'validity'):
            strict(str(r[k]) == str(m[k]), '矩阵/规则冲突 %s %s %s %s' % (rid, k, r[k], m[k]))
        strict(r['test_state'] == m['test_state'], '矩阵/规则 test_state冲突 '+rid)
    return True


def assert_no_duplicate_independent_counts(inp):
    ind = [r for r in inp.rules if r.get('count_as_independent_rule') is True]
    bad_parent = [r['rule_id'] for r in ind if r.get('children') or r.get('record_type') == 'group']
    strict(not bad_parent, '父子记录重复计入独立统计 '+str(sorted(bad_parent)))
    strict(len(ind) == len({r['rule_id'] for r in ind}), '重复规则ID计入独立统计')
    strict({r['rule_id'] for r in ind} == {r['rule_id'] for r in inp.rules if r['record_type'] == 'rule'}, '独立计数集合不等于全部 rule 记录')
    aliases_ind = sorted({r['rule_id'] for r in inp.rules if r['record_type'] == 'alias'} & {r['rule_id'] for r in ind})
    strict(not aliases_ind, '别名重复计入独立规则 '+str(aliases_ind))
    ids = {x['rule_id'] for x in inp.rules}
    for r in inp.rules:
        if r['record_type'] == 'rule':
            for g in r.get('legacy_rule_ids', []):
                strict(g in ids, 'legacy旧号无法追溯 '+r['rule_id']+' -> '+g)
    return True


def independent_conflicts(inp):
    return [r['rule_id'] for r in inp.rules if r['record_type'] == 'rule' and r.get('count_as_independent_rule') is True and r['validity'] == 'conflicting']


def conflicting_groups(inp):
    return [r['rule_id'] for r in inp.rules if r['record_type'] == 'group' and r.get('validity') == 'conflicting']


def assert_summary_matches_canonical_inventory(inp):
    S = inp.summary; E = inp.enforcement_summary; B = inp.baseline
    rows = inp.rules; RR = [r for r in rows if r['record_type'] == 'rule']; AC = [r for r in RR if r['validity'] == 'active']
    strict(S['total_records'] == len(rows) and S['independent_rules'] == len(RR), '总/独立数不符')
    strict(S['record_type_counts'] == dict(collections.Counter(r['record_type'] for r in rows)), '记录类型计数不符')
    strict(S['group_records_not_counted'] == sum(1 for r in rows if r['record_type'] == 'group') and S['alias_records_not_counted'] == sum(1 for r in rows if r['record_type'] == 'alias'), 'group/alias不计数不符')
    strict(S['validity_counts'] == {v: sum(r['validity'] == v for r in RR) for v in VALID}, '有效性汇总不符')
    for k in ('all_rule_enforcement_counts', 'automation_feasibility_all_rule_counts'):
        field = 'enforcement_level' if k == 'all_rule_enforcement_counts' else 'automation_feasibility'
        dom = ENF if field == 'enforcement_level' else FEAS
        strict(S[k] == {v: sum(r[field] == v for r in RR) for v in dom}, k+' 不符')
    strict(S['active_enforcement_counts'] == {e: sum(r['enforcement_level'] == e for r in AC) for e in ENF}, '活跃保护汇总不符')
    strict(S['active_feasibility_counts'] == {f: sum(r['automation_feasibility'] == f for r in AC) for f in FEAS}, '活跃可行性汇总不符')
    strict(S['validity_x_enforcement'] == {v: {e: sum(r['validity'] == v and r['enforcement_level'] == e for r in RR) for e in ENF} for v in VALID}, '有效性×保护交叉表不符')
    strict(E['validity_counts'] == S['validity_counts'] and E['active_enforcement_counts'] == S['active_enforcement_counts'] and E['active_feasibility_counts'] == S['active_feasibility_counts'], '双汇总不一致')
    strict(E['all_rule_enforcement_counts'] == S['all_rule_enforcement_counts'], '全部规则保护双汇总不一致')
    strict(E['rows'] == len(RR) and E['rules_total'] == len(RR) and E['covered_rules'] == len(RR), '证据汇总计数')
    strict(B['counts']['rule_total'] == len(RR) and B['counts']['rules_validity'] == S['validity_counts'], '基线摘要不一致')
    strict(B['counts']['active_enforcement_level_final'] == S['active_enforcement_counts'], '基线保护不一致')
    strict(E['automation_feasible_not_fully_protected'] == [r['rule_id'] for r in AC if r['automation_feasibility'] in ('full', 'partial') and r['enforcement_level'] not in ('E2', 'E3')], '可自动但未充分保护清单错')
    strict(E['must_judge_active_rule_ids'] == [r['rule_id'] for r in AC if r['automation_feasibility'] == 'judgment'], '判断清单错')
    strict(E['unknown_effective_rule_ids'] == [r['rule_id'] for r in AC if r['automation_feasibility'] == 'unknown'], '未知清单错')
    strict(E['active_U_rule_ids'] == [r['rule_id'] for r in AC if r['enforcement_level'] == 'U'], '活跃U清单错')
    strict(E['e0_active_rule_ids'] == [r['rule_id'] for r in AC if r['enforcement_level'] == 'E0'], '活跃E0清单错')
    strict(E['e3_rule_ids'] == [r['rule_id'] for r in RR if r['enforcement_level'] == 'E3'], 'E3清单错')
    strict(E['na_rules'] == [r['rule_id'] for r in RR if r['enforcement_level'] == 'NA'], 'NA清单错')
    expected_ind = independent_conflicts(inp); expected_grp = conflicting_groups(inp)
    strict(S.get('independent_conflicting_rule_ids') == expected_ind, '汇总独立冲突归属不符，应为 '+str(expected_ind))
    strict(S.get('conflicting_group_ids') == expected_grp, '汇总冲突分组归属不符，应为 '+str(expected_grp))
    strict(E.get('independent_conflicting_rule_ids') == expected_ind and E.get('conflicting_group_ids') == expected_grp, '证据汇总冲突归属不符')
    strict(all(r['record_type'] == 'rule' and r['count_as_independent_rule'] is True for r in RR if r['rule_id'] in expected_ind), '冲突父组/rule记录类型错误参与独立冲突统计')
    CE = inp.rules_csv
    strict(len(CE) == len(rows) and [x['rule_id'] for x in CE] == [x['rule_id'] for x in rows], 'CSV与JSONL ID或顺序不一致')
    for x, y in zip(CE, rows):
        for k in ('rule_id', 'record_type', 'validity', 'enforcement_level', 'automation_feasibility', 'subject', 'requirement', 'execution_path', 'parent_rule_id', 'count_as_independent_rule'):
            expected = y.get(k, '')
            if expected is None: expected = ''
            if isinstance(expected, bool): expected = str(expected)
            strict(x[k] == str(expected), 'CSV与JSONL不同步 %s %s: %r != %r' % (y['rule_id'], k, x[k], expected))
    oldids = [r['rule_id'] for r in inp.original_rules]
    strict(len(inp.original_rules) == 66 and len(set(oldids)) == 66, '原始66规则快照读取不完整')
    strict(S['legacy_root_ids'] == 66 and S['legacy_ids_all_preserved'] is True, '汇总声明旧号保留口径错误')
    strict({x['legacy_rule_id'] for x in inp.lineage} >= set(oldids), 'lineage 缺少原始规则编号')
    strict(len(inp.rules_index) >= 66, '基线规则索引缺原始编号')
    return True


def _validate_screening_links(inp):
    by = {r['rule_id']: r for r in inp.rules}
    for c in inp.conflicts:
        strict(c['rule_id'] in by, '冲突主rule_id悬空 '+str(c.get('ref')))
        for rr in c.get('rule_ids', []):
            strict(rr in by, '冲突引用悬空 '+str(c.get('ref'))+':'+rr)
    for s in inp.screening:
        for k in ('rule_ids', 'existing_rule_ids'):
            for rid in (s.get(k) or '').replace(',', ';').split(';'):
                if rid.strip():
                    strict(rid.strip() in by, 'screen引用悬空 '+s['path']+':'+rid)
    for r in inp.rules:
        if r.get('parent_rule_id'):
            strict(r['parent_rule_id'] in by, 'parent target missing '+r['rule_id'])
        if r['record_type'] == 'alias':
            strict(r['merged_into'] in by, 'alias目标missing '+r['rule_id'])
        for rid in r.get('legacy_rule_ids', []):
            strict(rid in by, 'legacy旧号无法追溯 '+rid)


def assert_document_and_rule_status_separated(inp):
    """Real bidirectional doc/rule link checks based on canonical rule sources (no count thresholds).

    expected links are derived per path from each canonical rule's `sources`:
      * every active independent rule must be listed on every source path in both coverage tables;
      * group/alias/historical records declaring sources are represented (not independent counts);
      * every listed ID must resolve and be justified by a rule citing this path (active or historical/group/alias)
        or by being an active rule's related_test for test-file coverage rows; no unexplained extra IDs;
      * documents.csv and file-coverage.csv must agree for the 492 .md paths;
      * non-Markdown source coverage lives only in file-coverage.csv.
    """
    by = {r['rule_id']: r for r in inp.rules}
    rule_records = [r for r in inp.rules if r['record_type'] == 'rule']
    expected_active = collections.defaultdict(set)
    expected_all = collections.defaultdict(set)
    for r in inp.rules:
        for s in r.get('sources', []):
            expected_all[s['path']].add(r['rule_id'])
            if r['record_type'] == 'rule' and r['validity'] == 'active':
                expected_active[s['path']].add(r['rule_id'])
    docs_by = {d['path']: d for d in inp.documents}
    fc_by = {f['path']: f for f in inp.file_coverage}
    strict(len(docs_by) == len(inp.documents) == 492, 'Markdown 文档清单不是492条唯一路径')
    strict(len(fc_by) == len(inp.file_coverage) == 6015, 'file-coverage 不是6015条唯一路径')
    strict(set(x['path'] for x in inp.documents) == {x['path'] for x in inp.file_coverage if x['extension'] == '.md'}, 'documents.csv 与 file-coverage 的 Markdown 路径集不一致')
    strict(all(d['extension'] == '.md' for d in inp.documents), 'documents.csv 含非 Markdown 文件')

    def check_table(rows, table_name):
        seen = set()
        for row in rows:
            path = row['path']; seen.add(path)
            strict('rule_ids' in row, table_name+' 缺 rule_ids 列 '+path)
            actual = parse_rule_ids(row['rule_ids'])
            for rid in actual:
                strict(rid in by, table_name+' 关联不存在的规则编号 '+path+':'+rid)
            need = expected_active.get(path, set())
            missing = need - actual
            strict(not missing, table_name+' 缺少有效规则关联 '+path+': '+str(sorted(missing)))
            allowed = expected_all.get(path, set()) | {r['rule_id'] for r in rule_records if r['validity'] == 'active' and path in (r.get('related_tests') or [])}
            unexplained = actual - allowed
            strict(not unexplained, table_name+' 出现无来源解释的关联 '+path+': '+str(sorted(unexplained)))
        # every effective Markdown source needs its doc row; non-Markdown sources only exist in file-coverage.csv
        for path, ids in expected_active.items():
            if table_name == 'documents.csv' and not path.endswith('.md'):
                continue
            if table_name == 'file-coverage.csv' and path not in seen:
                continue
            strict(path in seen, table_name+' 缺少有效规则来源路径 '+path+': '+str(sorted(ids)))
        return True

    check_table(inp.documents, 'documents.csv')
    check_table(inp.file_coverage, 'file-coverage.csv')
    for path, d in docs_by.items():
        a = parse_rule_ids(d['rule_ids']); b = parse_rule_ids(fc_by[path]['rule_ids'])
        strict(a == b, '两份覆盖清单对同一 Markdown 路径关联不一致 '+path+': '+str(sorted(a ^ b)))
    # non-Markdown source files are legitimately only in file-coverage.csv and must carry active-rule links
    for path, ids in expected_active.items():
        if path.endswith('.md'):
            continue
        strict(path in fc_by, 'file-coverage.csv 缺少有效规则的非Markdown来源 '+path+': '+str(sorted(ids)))
        strict(ids <= parse_rule_ids(fc_by[path]['rule_ids']), 'file-coverage.csv 非Markdown来源缺少有效规则关联 '+path+': '+str(sorted(ids - parse_rule_ids(fc_by[path]['rule_ids']))))
    for d in inp.documents:
        for k in ORIGINAL_DOC_FIELDS:
            strict(k in d and str(d[k]).strip() != '', 'documents.csv 缺少原始文档统计字段 '+d['path']+' '+k)
    orig = {x['path']: x for x in inp.original_documents}
    strict(set(orig) == set(docs_by), 'documents.csv 路径集与原始492份不一致')
    for p, o in orig.items():
        for k in ('directory', 'extension', 'bytes', 'chars', 'lines', 'git_blob_bytes', 'headings', 'date_literals', 'purpose_category',
                  'coverage_validity', 'coverage_review_status', 'stage_or_validity', 'stage_basis', 'automatic_load_evidence',
                  'recorded_inbound_mentions', 'inbound_reference_rows', 'exact_duplicate_group_size', 'coverage_purpose'):
            strict(str(docs_by[p].get(k)) == str(o[k]), 'documents.csv 原始统计被改写/丢失 '+p+' '+k)
    strict(sum(int(d['git_blob_bytes']) for d in inp.documents) == 8292930, 'Git规范化Markdown总大小不守恒')
    scr = inp.screening
    strict(len(scr) == 233 and len({s['path'] for s in scr}) == 233 and all(s['decision'] and s['rationale'] for s in scr), '233项补充筛选不完整')
    smap = {s['path']: s for s in scr}
    for d in inp.documents:
        strict(d['review_status'] != 'indexed-not-reviewed', '仍有未审文档 '+d['path'])
        s = smap.get(d['path'])
        smap.get(d['path']) is not None and strict(d['review_status'] == s['decision'] and d['purpose'] == s['purpose'] and d.get('validity') == s['document_status'], '补充审查处置未保留在documents '+d['path'])
        if s:
            strict(d.get('screening_rationale') == s['rationale'], 'documents 缺筛选理由 '+d['path'])
    strict(all(str(f['review_status']) != 'indexed-not-reviewed' for f in inp.file_coverage if f['extension'] == '.md'), 'file-coverage 仍有未审Markdown')
    strict(all(f.get('screening_rationale') == smap[f['path']]['rationale'] for f in inp.file_coverage if f['path'] in smap), 'file-coverage 丢失补充筛选理由')
    for r in rule_records:
        for k in ('source_document_status', 'validity', 'source_recommended_action', 'rule_recommended_action'):
            strict(k in r, '文件/规则状态字段没有分开 '+r['rule_id']+' '+k)
        strict(r['validity'] in VALID and r['rule_recommended_action'], '规则效力或建议缺 '+r['rule_id'])
    strict(sum(1 for r in rule_records if r['validity'] == 'active' and r['enforcement_level'] == 'NA') == 0, 'active规则误NA')
    return True


def assert_no_orphan_rule_references(inp):
    _validate_screening_links(inp)
    E = inp.enforcement_summary
    by = {r['rule_id']: r for r in inp.rules}
    for k in ('active_U_rule_ids', 'e0_active_rule_ids', 'e3_rule_ids', 'na_rules', 'unknown_effective_rule_ids', 'must_judge_active_rule_ids', 'independent_conflicting_rule_ids', 'conflicting_group_ids'):
        strict(set(E.get(k, [])) <= set(by), '清单悬空或缺失 '+k)
    return True


def assert_legacy_all_preserved(inp):
    """Compare original PH1 rule-id table to canonical current rules (real check)."""
    original_ids = {r['rule_id'] for r in inp.original_rules}
    strict(len(inp.original_rules) == 66 and len(original_ids) == 66, '原始规则表读取异常')
    current_ids = {r['rule_id'] for r in inp.rules}
    missing = original_ids - current_ids
    strict(not missing, '原始规则编号丢失：' + str(sorted(missing)))
    by = {r['rule_id']: r for r in inp.rules}
    for rid in original_ids:
        r = by[rid]
        if r['record_type'] == 'group':
            strict(r.get('count_as_independent_rule') is False and r.get('children'), '父级分组不计数或子项缺失 '+rid)
        if r['record_type'] == 'alias':
            strict(r.get('count_as_independent_rule') is False and r.get('merged_into'), 'alias不计数或目标缺失 '+rid)
    S = inp.summary
    strict(S.get('legacy_ids_all_preserved') is True and S.get('legacy_root_ids') == 66, '旧号保留汇总口径错误')
    cids = {x['canonical_rule_id'] for x in inp.lineage}
    strict(original_ids <= cids, 'lineage 中缺原始规则编号：' + str(sorted(original_ids - cids)))
    for x in inp.lineage:
        strict(x['canonical_rule_id'] in by, 'lineage 指向不存在编号 '+x['canonical_rule_id'])
    # legacy_rule_ids may reference any canonical record ID (old 66 or R1 new IDs whose alias/merge is traced in lineage);
    # every reference must resolve and every lineage legacy id must be a canonical/old id known in this tree.
    all_ids = {r['rule_id'] for r in inp.rules}
    for r in inp.rules:
        for old in r.get('legacy_rule_ids', []):
            strict(old in all_ids, 'legacy_rule_ids 含不可解析编号 '+r['rule_id']+' '+str(old))
    for x in inp.lineage:
        strict(x['legacy_rule_id'] in all_ids, 'lineage legacy 编号不可解析 '+x['legacy_rule_id'])
    return True


def run_checks(inputs):
    """Single formal entry used by CLI and negative-injection selftest."""
    if not isinstance(inputs, AuditInputs):
        raise Reject('run_checks 需要 AuditInputs')
    assert_unique_rule_ids(inputs)
    assert_no_duplicate_independent_counts(inputs)
    assert_no_circular_rule_groups(inputs)
    assert_legacy_all_preserved(inputs)
    assert_valid_parent_child_links(inputs)
    assert_all_effective_rules_assessed(inputs)
    n = assert_all_source_ranges_valid(inputs)
    strict(n > 0, '来源区间计数为0')
    assert_enforcement_matrix_matches_rules(inputs)
    assert_summary_matches_canonical_inventory(inputs)
    assert_no_orphan_rule_references(inputs)
    assert_document_and_rule_status_separated(inputs)
    return True


if __name__ == '__main__':
    try:
        inp = load_inputs()
        checks = run_checks(inp)
        print('PASS formal consistency: {} rule records, {} unique IDs, {} independent, {} matrix rows; {} tracked coverage rows, {} Markdown rows, {} screened rows; {} conflicts; all references resolve.'.format(len(inp.rules), len(set(r['rule_id'] for r in inp.rules)), sum(1 for r in inp.rules if r['record_type'] == 'rule'), len(inp.matrix), len(inp.file_coverage), len(inp.documents), len(inp.screening), len(inp.conflicts)))
    except Reject as e:
        print('REJECT:', e)
        raise SystemExit(1)
