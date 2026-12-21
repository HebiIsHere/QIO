# -*- coding: utf-8 -*-
"""文档一致性检查器自身的回归（扩展名匹配顺序 + 历史索引与当前状态拆分保护）。

为什么值得单独测：check_docs.py 是维护文档引用与索引一致性的主要自动检查，
它自己坏掉是静默的。既有事故（2026-10-02）：扩展名候选写成 json|jsonl，
正则引擎先匹配 json，于是 x.jsonl 被截成 x.json，所有 .jsonl 路径都报不存在。

2026-12-21 状态文档拆分后新增最小定向反例：历史索引必须按显式事件标识解析，
同号事件的各自状态/定位不得被后写覆盖；当前状态来源缺失、当前非法状态值、入口日期
落后和引用不存在编号必须能被检出。所有反例只用合成文本/临时目录，不污染真实文档。
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CHECK_DOCS = REPO / 'scripts' / 'check_docs.py'


def _module():
    spec = importlib.util.spec_from_file_location('qio_check_docs', CHECK_DOCS)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_path_like_keeps_the_full_extension():
    check = _module()
    text = (
        '见 `backend/evals/topic_threshold/cases.jsonl` 与 '
        '`docs/releases/release-history.jsonl`'
    )
    assert check.PATH_LIKE.findall(text) == [
        'backend/evals/topic_threshold/cases.jsonl',
        'docs/releases/release-history.jsonl',
    ]


def test_path_like_still_matches_the_other_extensions():
    check = _module()
    for token in (
        'backend/evals/baseline.json',
        'scripts/release_gate.py',
        'docs/architecture.md',
        'frontend/src-tauri/tauri.conf.json',
    ):
        assert check.PATH_LIKE.findall(f'`{token}`') == [token], token


def test_script_like_matches_script_paths():
    check = _module()
    assert check.SCRIPT_LIKE.findall('`scripts/frozen_worker_smoke.py`') == [
        'scripts/frozen_worker_smoke.py'
    ]


# ---- 合成历史索引夹具：只测解析与归属，不复制真实历史正文 ----
def _event_row(number, event_id, title, status):
    """一条 §三 显式事件行（status=None 表示原题无机器 Status）。"""
    if status is None:
        raw = '原题下无 Status（仅正文验收结论）'
    else:
        raw = f'`{status}`（原行 7）'
    return f'| {number} / `{event_id}` | {title} | {raw} | [原文](a.md#{event_id}) | |'


def _dup_row(number, first, second):
    return (
        f'| **{number}** | `{first[0]}` · {first[1]} · `{first[2]}`（原行 7） · '
        f'[定位](a.md#{first[0]}) | `{second[0]}` · {second[1]} · `{second[2]}`（原行 8） · '
        f'[定位](a.md#{second[0]}) | 两项独立事件 |'
    )


def _history_fixture():
    return '\n'.join(
        [
            '# 历史索引（合成测试夹具）',
            '## 三、有 M/P 编号的里程碑与历史事件',
            '| 原编号 / 事件标识 | 标题 | 原Status | 定位 | 说明 |',
            '| --- | --- | --- | --- | --- |',
            _event_row('P116', 'ev-p116-release', 'P116 — v0.3.4 发布', 'completed'),
            _event_row('P116', 'ev-p116-delta', 'P116 — 增量更新 M3a-1', 'partial'),
            '## 四、九组重复编号：各业务事件分别保留',
            _dup_row('P116', ('ev-p116-release', 'P116 — v0.3.4 发布', 'completed'),
                     ('ev-p116-delta', 'P116 — 增量更新 M3a-1', 'partial')),
            '',
        ]
    )


def _parse_fixture(check, tmp_path, index_text, archive_text="<a id=\"ev-p116-release\"></a>\n<a id=\"ev-p116-delta\"></a>\n"):
    history = tmp_path / "docs" / "status" / "history"
    history.mkdir(parents=True, exist_ok=True)
    (history / 'README.md').write_text(index_text, encoding='utf-8')
    (history / 'a.md').write_text(archive_text, encoding='utf-8')
    check.HISTORY_INDEX = history / "README.md"
    check.HISTORY_DIR = history
    errors: list[str] = []
    return check.parse_history_events(errors), errors


def test_history_index_keeps_both_events_of_one_number(tmp_path):
    """同一历史编号对应两个真实事件：各自状态分别保留，后写不覆盖。"""
    check = _module()
    events, errors = _parse_fixture(check, tmp_path, _history_fixture())
    assert errors == []
    assert events['ev-p116-release']['status'] == 'completed'
    assert events['ev-p116-delta']['status'] == 'partial'
    assert events['ev-p116-release']['original_id'] == events['ev-p116-delta']['original_id'] == 'P116'
    assert events['ev-p116-release']['target'] != events['ev-p116-delta']['target']
    # 兼容字典不把重号任意取成一个状态来冒充唯一事实
    assert 'P116' not in check.parse_status_milestones()


def test_history_index_rejects_overwrite_and_bad_status(tmp_path):
    check = _module()
    text = _history_fixture().replace('| P116 / `ev-p116-delta` |', '| P116 / `ev-p116-release` |')
    events, errors = _parse_fixture(check, tmp_path, text)
    assert any('重复' in e for e in errors), errors
    assert events['ev-p116-release']['status'] == 'completed'
    bad = _history_fixture().replace('`partial`（原行 7）', '`shipped`（原行 7）')
    events, errors = _parse_fixture(check, tmp_path, bad)
    assert any('shipped' in e for e in errors), errors
    assert events['ev-p116-delta']['status'] == 'shipped'


def test_history_status_values_and_anchors_detected(tmp_path):
    check = _module()
    events, errors = _parse_fixture(check, tmp_path, _history_fixture())
    check.check_status_values(events, errors)
    assert errors == []
    events['ev-p116-delta']['status'] = 'shipped'
    declared: list[str] = []
    check.check_status_values(events, declared)
    assert any('shipped' in e for e in declared), declared
    check.check_history_index_links(events, errors)
    assert errors == []
    events, errors = _parse_fixture(check, tmp_path, _history_fixture(), archive_text='<a id="ev-p116-release"></a>\n')
    check.check_history_index_links(events, errors)
    assert any('ev-p116-delta' in e and '锚点' in e for e in errors), errors


def test_history_index_missing_or_ambiguous_duplicate_rows(tmp_path):
    check = _module()
    old = check.HISTORY_INDEX
    check.HISTORY_INDEX = tmp_path / 'nope.md'
    missing: list[str] = []
    assert check.parse_history_events(missing) == {}
    assert any('缺少历史索引' in e for e in missing), missing
    check.HISTORY_INDEX = old
    row = _dup_row("P116", ("ev-p116-release", "P116 — v0.3.4 发布", "completed"), ("ev-p116-delta", "P116 — 增量更新 M3a-1", "partial"))
    text = _history_fixture().replace(row, '| --- | --- | --- | --- |')
    events, errors = _parse_fixture(check, tmp_path, text)
    assert any('逐个列出' in e or '缺失' in e for e in errors), errors
    text = _history_fixture().replace('增量更新 M3a-1 · `partial`', '增量更新 M3a-1 · `completed`')
    events, errors = _parse_fixture(check, tmp_path, text)
    assert any('状态' in e for e in errors), errors
    assert events['ev-p116-delta']['status'] == 'partial'


def test_history_sample_is_not_a_current_snapshot(tmp_path):
    """历史旧统计不当当前统计；不同阶段结论不合并。"""
    check = _module()
    history = tmp_path / 'history'
    history.mkdir()
    archive = history / 'old.md'
    archive.write_text('# 历史原文\n\n- 测试 12 个通过。\n\n- P116 增量更新当时为 partial。\n', encoding='utf-8')
    current = tmp_path / 'features.md'
    current.write_text('历史 12 个测试通过。\n', encoding='utf-8')
    hits = [doc.name for doc in (archive, current) if check.HARDCODED.search(check.read(doc))]
    assert hits == ['features.md'], hits
    events, parse_errors = _parse_fixture(check, tmp_path / "fixture", _history_fixture())
    assert parse_errors == []
    doc = tmp_path / 'doc.md'
    doc.write_text('发布事件 ev-p116-release 尚未实现。\n增量更新 ev-p116-delta 尚未实现。\n', encoding='utf-8')
    old_docs, old_cur = check.OTHER_DOCS, check.CURRENT_STATUS_DOCS
    check.OTHER_DOCS, check.CURRENT_STATUS_DOCS = [doc], []
    synthetic_errors: list[str] = []
    try:
        check.check_contradictions(events, synthetic_errors)
    finally:
        check.OTHER_DOCS, check.CURRENT_STATUS_DOCS = old_docs, old_cur
    assert len(synthetic_errors) == 1 and 'ev-p116-release' in synthetic_errors[0], synthetic_errors


def test_current_entry_date_and_missing_source_detected(tmp_path):
    check = _module()
    today = date(2026, 12, 21)
    entry = '# 当前状态\n\n最后核对：2026-12-21\n\n当前已实现 X。\n'
    assert check.current_entry_date_problem(entry, [("features.md", "最后核对：2026-12-21\n")], today=today) is None
    stale = check.current_entry_date_problem(entry, [("features.md", "最后核对：2026-12-22\n")], today=date(2026, 12, 22))
    assert stale is not None  # 当前记录已记到明天时，今天的入口「最后核对」落后 → 检出
    stale_old = check.current_entry_date_problem(entry.replace('2026-12-21', '2026-12-19'), [('limitations.md', '最后核对：2026-12-20\n')], today=today)
    assert stale_old is not None
    future_only = check.current_entry_date_problem(entry, [("features.md", "路线图 2026-12-30。\n")], today=today)
    assert future_only is None
    assert check.last_checked_problem("最后核对：2026-12-21\n", today=today) is None
    assert check.last_checked_problem("# 无日期\n", today=today) is not None
    old_cur = check.CURRENT_STATUS_DOCS
    check.CURRENT_STATUS_DOCS = [tmp_path / 'status.md', tmp_path / 'features.md', tmp_path / 'limitations.md']
    try:
        errors: list[str] = []
        check.check_current_sources(errors)
        assert len(errors) == 3 and all('缺少当前状态文档' in e for e in errors), errors
    finally:
        check.CURRENT_STATUS_DOCS = old_cur


def test_referenced_missing_milestone_detected(tmp_path):
    check = _module()
    doc = tmp_path / 'doc.md'
    doc.write_text('参见 P999。\n参见 ev-p116-release。\n', encoding='utf-8')
    events, errors = _parse_fixture(check, tmp_path / "fixture", _history_fixture())
    old_cur, old_other = check.CURRENT_STATUS_DOCS, check.OTHER_DOCS
    check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = [doc], []
    try:
        check.check_milestone_refs(events, errors)
    finally:
        check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = old_cur, old_other
    assert any('P999' in e for e in errors), errors
    assert not any('P116' in e for e in errors), errors


def test_inline_paths_still_checked_inside_backticks(tmp_path):
    """反引号内的仓库路径仍逐个校验；只把路径本身放在反引号内（命令整体不被当作路径）。"""
    check = _module()
    cmd = 'cd backend; python `backend/no_such_module.py`'
    assert check.PATH_LIKE.findall(cmd) == ['backend/no_such_module.py'], check.PATH_LIKE.findall(cmd)
    # PATH_LIKE 只匹配反引号包围的仓库路径 token；整条命令在反引号内时由 MODULE_LIKE 检查 -m 模块，不把命令文本误当路径。
    doc = tmp_path / 'doc.md'
    doc.write_text(cmd + '\n见 `scripts/no_such_script.py`。\n', encoding='utf-8')
    old_cur, old_other = check.CURRENT_STATUS_DOCS, check.OTHER_DOCS
    check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = [doc], []
    try:
        errors: list[str] = []
        check.check_referenced_paths(errors)
        cmd_errors: list[str] = []
        check.check_referenced_commands(cmd_errors)
    finally:
        check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = old_cur, old_other
    assert len(errors) == 2 and any('no_such_module.py' in e for e in errors) and any('no_such_script.py' in e for e in errors), errors


def test_bare_duplicate_number_contradiction_only_when_all_events_completed(tmp_path):
    """重号同时存在 completed 与 partial：裸编号"未实现"不能推出对任一事件的具体矛盾；
    显式归属 completed 事件的矛盾说辞仍检出。"""
    check = _module()
    events, errors = _parse_fixture(check, tmp_path / 'fixture', _history_fixture())
    assert errors == []
    doc = tmp_path / 'doc.md'
    doc.write_text('P116 尚未实现。\nP116 completed 也已实现。\nev-p116-release 未实现。\n', encoding='utf-8')
    old_cur, old_other = check.CURRENT_STATUS_DOCS, check.OTHER_DOCS
    check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = [], [doc]
    try:
        contradictions: list[str] = []
        check.check_contradictions(events, contradictions)
    finally:
        check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = old_cur, old_other
    assert len(contradictions) == 1 and 'ev-p116-release' in contradictions[0], contradictions


def _current_status_errors(check, doc, text):
    doc.write_text(text, encoding='utf-8')
    old_cur = check.CURRENT_STATUS_DOCS
    check.CURRENT_STATUS_DOCS = [doc]
    try:
        errors: list[str] = []
        check.check_current_status_values(errors)
    finally:
        check.CURRENT_STATUS_DOCS = old_cur
    return errors


def test_current_status_rejects_invalid_value(tmp_path):
    check = _module()
    doc = tmp_path / 'features.md'
    errors = _current_status_errors(check, doc, '- **Status：** shipped（已完成）\n')
    assert len(errors) == 1 and 'features.md:1' in errors[0] and 'shipped' in errors[0], errors
    errors = _current_status_errors(check, doc, '- **Status：** completed-ish\nStatus: 已完成\n')
    assert len(errors) == 2 and 'features.md:1' in errors[0] and 'features.md:2' in errors[1], errors


def test_current_status_accepts_valid_values(tmp_path):
    check = _module()
    doc = tmp_path / 'features.md'
    text = '- **Status：** completed（实现与验证）\n- **Status：** partial\nStatus: active\n- Status: planned\n'
    assert _current_status_errors(check, doc, text) == []


def test_current_status_allows_documents_without_field(tmp_path):
    check = _module()
    doc = tmp_path / 'limitations.md'
    text = '# 当前限制\n\n普通说明，提及 Status 字段并非实际状态字段；已实现的功能不等同全部验证通过。\n'
    assert _current_status_errors(check, doc, text) == []


def test_the_repository_docs_are_consistent():
    """整份检查必须通过。"""
    check = _module()
    assert check.main() == 0
