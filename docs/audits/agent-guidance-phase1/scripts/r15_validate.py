# -*- coding: utf-8 -*-
"""Audit delta validation incl REAL in-memory negative injection via formal consistency_audit.run_checks.

NOT product tests. Every negative calls the same run_checks(AuditInputs) as the formal CLI after
mutating a deep copy of load_inputs() in memory; delivered audit files are never written here.
"""
import argparse, copy, importlib.util, json, pathlib, sys
A = pathlib.Path(__file__).resolve().parent.parent; ROOT = A.parents[2]
sys.dont_write_bytecode = True


def _load():
    spec = importlib.util.spec_from_file_location('audit_consistency', A / 'scripts/consistency_audit.py')
    mod = importlib.util.module_from_spec(spec); sys.modules['audit_consistency'] = mod; spec.loader.exec_module(mod)
    return mod


def run_negative_suite(inputs=None):
    """Negative injection + positive/restore, all through the SAME formal run_checks."""
    ca = _load()
    original = ca.load_inputs(ROOT) if inputs is None else inputs
    assert ca.run_checks(original) is True, '原始正确数据必须先通过正式检查'
    cases = []

    def expect_reject(name, mutator, reason_must_contain):
        modified = copy.deepcopy(original)
        mutator(modified)
        try:
            ca.run_checks(modified)
        except ca.Reject as e:
            msg = str(e)
            assert reason_must_contain in msg, f'{name} 被无关闭原因拒绝: {msg}'
            cases.append({'case': name, 'observed': 'REJECT', 'reason': 'Reject: ' + msg[:240], 'reason_matched': reason_must_contain})
        except Exception as e:
            raise AssertionError(f'{name} 因非 Reject 异常被误判为成功拒绝: {type(e).__name__}: {e}')
        else:
            raise AssertionError('formal checker missed injected error: ' + name)

    def rule(rows, rid):
        return next(r for r in rows if r['rule_id'] == rid)

    def duplicate(inp):
        inp.rules.append(copy.deepcopy(inp.rules[0]))
    expect_reject('重复规则编号', duplicate, '重复 rule_id')

    def missing_parent(inp):
        r = copy.deepcopy(rule(inp.rules, 'R0044-02')); r.update(rule_id='R0900-01', parent_rule_id='R9999', legacy_rule_ids=[])
        inp.rules.append(r)
    expect_reject('不存在父规则', missing_parent, '不存在的父规则')

    def cycle(inp):
        # R0044 already lists R0044-01 as child (child.parent=R0044); make the group point back to that child.
        rule(inp.rules, 'R0044')['parent_rule_id'] = 'R0044-01'
    expect_reject('父子规则循环', cycle, '父子关系循环')

    def dbl(inp):
        # Keep the group shape/children link intact but (illegally) count the group record as independent too.
        g = rule(inp.rules, 'R0044'); g['count_as_independent_rule'] = True
    expect_reject('父子规则重复计数', dbl, '父子记录重复计入独立统计')

    def bad_class(inp):
        rule(inp.rules, 'R0044-01')['validity'] = 'invalid-status'
    expect_reject('非法分类值', bad_class, '非法有效性')

    def missing_assess(inp):
        rule(inp.rules, 'R0044-01')['assessment_basis'] = ''
    expect_reject('有效规则缺少评估依据', missing_assess, '缺失保护评估或具体原因')

    PATH = 'docs/r9h13-contract.md'; RID = 'R0120'
    strict_true = lambda cond, msg: (_ for _ in ()).throw(AssertionError(msg)) if not cond else True

    def ids(val):
        return [x for x in (val or '').split(';') if x]

    def drop_doc(inp):
        row = next(d for d in inp.documents if d['path'] == PATH)
        assert RID in ids(row['rule_ids']), '基线的 ' + PATH + ' 必须含 ' + RID
        row['rule_ids'] = ';'.join(x for x in ids(row['rule_ids']) if x != RID)
    expect_reject('仅documents.csv删除R0120关联', drop_doc, "documents.csv 缺少有效规则关联 docs/r9h13-contract.md: ['R0120']")

    def drop_fc(inp):
        row = next(f for f in inp.file_coverage if f['path'] == PATH)
        assert RID in ids(row['rule_ids'])
        row['rule_ids'] = ';'.join(x for x in ids(row['rule_ids']) if x != RID)
    expect_reject('仅file-coverage.csv删除R0120关联', drop_fc, 'file-coverage.csv 缺少有效规则关联 '+PATH)

    def drop_both(inp):
        drop_doc(inp); drop_fc(inp)
    expect_reject('两份清单同时删除R0120关联', drop_both, '缺少有效规则关联')

    def drop_original_id(inp):
        # R0066 is one of the original 66 PH1 rule IDs (obsolete leaf); deleting it must be caught by the legacy-ID check.
        assert 'R0066' in {r['rule_id'] for r in inp.original_rules}
        inp.rules = [r for r in inp.rules if r['rule_id'] != 'R0066']
    expect_reject('删除一个原始规则编号', drop_original_id, '原始规则编号丢失')

    def drop_doc_field(inp):
        for d in inp.documents:
            d.pop('chars')
    expect_reject('删除必须保留的原始文档统计字段', drop_doc_field, '缺少原始文档统计字段')

    def corrupt_doc_stat(inp):
        d = next(d for d in inp.documents if d['path'] == 'AGENTS.md'); d['chars'] = '99999'
    expect_reject('改写原始文档统计值', corrupt_doc_stat, '原始统计被改写/丢失')

    def doc_cross_path_diff(inp):
        row = next(d for d in inp.documents if d['path'] == PATH)
        current = ids(row['rule_ids'])
        assert 'R0006' not in current
        extra = ';'.join(sorted(set(current) | {'R0006'}))
        row['rule_ids'] = extra
    # A one-sided extra ID makes the two tables differ; the per-table justified-link rule rejects it first.
    expect_reject('两份覆盖清单出现未经解释的关联差异(单侧加无来源编号)', doc_cross_path_diff, '出现无来源解释的关联')

    def unexplained(inp):
        row = next(f for f in inp.file_coverage if f['path'] == '.github/workflows/ci.yml')
        row['rule_ids'] = ';'.join(ids(row['rule_ids']) + ['R0120'])
    expect_reject('来源清单出现无来源解释的规则编号', unexplained, '出现无来源解释的关联')

    def unknown_rule(inp):
        row = next(d for d in inp.documents if d['path'] == PATH); row['rule_ids'] = row['rule_ids'] + ';R9999'
    expect_reject('文档关联不存在的规则编号', unknown_rule, '关联不存在的规则编号')

    def matrixclash(inp):
        m = rule(inp.matrix, 'R0044-01'); m['enforcement_level'] = 'E1' if m['enforcement_level'] != 'E1' else 'E0'
    expect_reject('规则表与保护矩阵不一致', matrixclash, '矩阵/规则冲突')

    def badsum(inp):
        inp.summary['validity_counts']['active'] += 1
    expect_reject('汇总统计与真实记录不一致', badsum, '有效性汇总不符')

    def refbad(inp):
        inp.source_line_counts['docs/r9h13-contract.md'] = 10
    expect_reject('来源文件或行号无效', refbad, '来源行号越界')

    def s3_group(inp):
        inp.summary['independent_conflicting_rule_ids'] = ['R0092']
    expect_reject('R0092父级错误参与独立冲突统计', s3_group, '汇总独立冲突归属不符')

    def s3_group_record(inp):
        g = rule(inp.rules, 'R0092'); g['count_as_independent_rule'] = True   # conflicting parent group illegally counted as independent
    expect_reject('冲突父组R0092错误参与独立统计', s3_group_record, '父子记录重复计入独立统计')

    # Positive controls: legal coexistence already exists in correct data (historical doc with active child) + explicit copy remains legal
    hist = [r['rule_id'] for r in original.rules if r['validity'] == 'active' and r['record_type'] == 'rule' and any(s['path'] == PATH for s in r.get('sources', []))]
    assert hist and RID in hist, '正确数据必须含历史文件来源的现行有效规则'
    restored = copy.deepcopy(original)
    assert ca.run_checks(restored) is True, '恢复正确数据后必须再次通过'
    # Positive: adding a legitimate new active rule to canonical data + both coverage tables + related structures is too broad; prove legal historical + child coexist already passes.
    return {'kind': 'formal in-memory negative injection via consistency_audit.run_checks; not application tests', 'total': len(cases), 'rejected': len(cases), 'cases': cases, 'positive': {'original_data': 'PASS', 'restored_copy_after_negative_suite': 'PASS', 'historical_doc_current_active_rule_ids': hist, 'historical_doc_current_active_rule_count': len(hist)}}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--selftest', action='store_true'); args = ap.parse_args()
    if args.selftest:
        res = run_negative_suite(); print(json.dumps(res, ensure_ascii=False, indent=2)); return
    ca = _load(); inp = ca.load_inputs(ROOT); assert ca.run_checks(inp)
    S = inp.summary; docs = inp.documents; screen = inp.screening
    print('DATA', json.dumps({'records': S['total_records'], 'independent': S['independent_rules'], 'validity': S['validity_counts'], 'active_levels': S['active_enforcement_counts'], 'active_feasibility': S['active_feasibility_counts'], 'source_files': S['direct_rule_source_files'], 'ranges': S['source_ranges_validated'], 'screened': len(screen), 'remaining_unreviewed': sum(1 for d in docs if d['review_status'] == 'indexed-not-reviewed')}, ensure_ascii=False))
    import subprocess
    subprocess.check_call([sys.executable, '-B', str(A / 'scripts/r15_generate.py'), '--check', '--repo-root', str(ROOT)])
    print('GENERATOR_CHECK PASS')


if __name__ == '__main__':
    main()
