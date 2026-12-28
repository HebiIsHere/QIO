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




# ---- B2：结构化归档归属、一次读取复用与当前维护文档引用 ----
def _archive_index():
    """带两个重号 P116 事件和两个不同层级 P36 事件的合成索引。"""
    return '\n'.join(
        [
            '# 历史索引（合成测试夹具）',
            '## 三、有 M/P 编号的里程碑与历史事件',
            '| 原编号 / 事件标识 | 标题 | 原Status | 定位 | 说明 |',
            '| --- | --- | --- | --- | --- |',
            _event_row('P116', 'ev-p116-release', 'P116 — 发布', 'completed'),
            _event_row('P116', 'ev-p116-delta', 'P116 — 增量', 'partial'),
            _event_row('P36', 'h2-p36-materials', 'P36 — 材料（h2）', None),
            _event_row('P36', 'ev-p36', 'P36 — 自由尺寸（h3）', 'completed'),
            '## 四、九组重复编号：各业务事件分别保留',
            _dup_row('P116', ('ev-p116-release', 'P116 — 发布', 'completed'),
                     ('ev-p116-delta', 'P116 — 增量', 'partial')),
            '',
        ]
    )


def _archive_text():
    """每个事件锚点紧跟自己的原标题与 Status；h2 P36 只有验收结论。"""
    return '\n'.join(
        [
            '<a id="ev-p116-release"></a>',

            '### P116 — 发布',

            '- **Status：** completed（定向验证）',

            '<a id="ev-p116-delta"></a>',

            '### P116 — 增量',

            '- **Status：** partial（历史边界）',

            '<a id="h2-p36-materials"></a>',

            '## P36 — 材料（h2）',

            '验收结论，无机器 Status。',

            '<a id="ev-p36"></a>',

            '### P36 — 自由尺寸（h3）',

            '- **Status：** completed',
            '',
        ]
    )


def _archive_records(check, events, errors):
    """按真实调用顺序加载归档一次，再做事件记录比对。"""
    archives: dict = {}
    check.check_history_index_links(events, errors, archives)
    check.check_history_archive_records(events, errors, archives)
    return archives


def test_archive_records_match_explicit_titles_statuses_and_p36_levels(tmp_path):
    check = _module()
    events, errors = _parse_fixture(check, tmp_path, _archive_index(), _archive_text())
    assert errors == []
    _archive_records(check, events, errors)
    assert errors == [], errors
    assert events['ev-p116-release']['status'] == 'completed'
    assert events['ev-p116-delta']['status'] == 'partial'
    assert events['h2-p36-materials']['status'] is None
    assert events['ev-p36']['status'] == 'completed'
    assert events['h2-p36-materials']['title'] == 'P36 — 材料（h2）'
    assert events['ev-p36']['title'] == 'P36 — 自由尺寸（h3）'


def test_interleaved_history_status_anchor_owns_only_its_event(tmp_path):
    """同号两事件交错原文：partial 属设置块，独立的 <event>-status 锚点声明 completed 属另一事件。"""
    check = _module()
    index = '\n'.join(
        [
            '# 历史索引（合成测试夹具）',
            '## 三、有 M/P 编号的里程碑与历史事件',
            '| 原编号 / 事件标识 | 标题 | 原Status | 定位 | 说明 |',
            '| --- | --- | --- | --- | --- |',
            _event_row('P112', 'ev-p112-pm-records', 'P112 — 记录组', 'completed'),
            _event_row('P112', 'ev-p112-settings-review', 'P112 — 设置复核', 'partial'),
            '## 四、九组重复编号：各业务事件分别保留',
            _dup_row('P112', ('ev-p112-pm-records', 'P112 — 记录组', 'completed'),
                     ('ev-p112-settings-review', 'P112 — 设置复核', 'partial')),
            '',
        ]
    )
    archive = '\n'.join(
        [
            '<a id="ev-p112-pm-records"></a>',
            '### P112 — 记录组',
            '<a id="ev-p112-settings-review"></a>',
            '### P112 — 设置复核',
            '- **Status：** partial（设置待实机核对）',
            '<a id="ev-p112-pm-records-status"></a>',
            '- **Status：** completed',
            '',
        ]
    )
    events, errors = _parse_fixture(check, tmp_path, index, archive)
    assert errors == []
    _archive_records(check, events, errors)
    assert errors == [], errors


def test_archive_records_detect_title_status_and_ownership_drift(tmp_path):
    check = _module()
    # 归档原标题被改：标题与索引不一致。
    bad_title = _archive_text().replace('### P116 — 增量', '### P116 — 已经改名')
    events, errors = _parse_fixture(check, tmp_path / 'title', _archive_index(), bad_title)
    _archive_records(check, events, errors)
    assert any('ev-p116-delta' in e and '标题' in e for e in errors), errors
    # 归档明确的 Status 与索引原状态不同。
    bad_status = _archive_text().replace('`partial`（历史边界）', '`completed`（被改）')
    bad_status = bad_status.replace('- **Status：** partial（历史边界）', '- **Status：** completed（被改）')
    events, errors = _parse_fixture(check, tmp_path / 'status', _archive_index(), bad_status)
    _archive_records(check, events, errors)
    assert any('ev-p116-delta' in e and '状态' in e and 'partial' in e and 'completed' in e for e in errors), errors
    # 同一事件块里出现两个互相冲突的结构化 Status 记录。
    conflict = _archive_text().replace(
        '- **Status：** partial（历史边界）',
        '- **Status：** partial（历史边界）\n- **Status：** completed（另一记录）',
    )
    events, errors = _parse_fixture(check, tmp_path / 'conflict', _archive_index(), conflict)
    _archive_records(check, events, errors)
    assert any('ev-p116-delta' in e and '冲突' in e for e in errors), errors
    # 非法原始状态词。
    illegal = _archive_text().replace('- **Status：** partial（历史边界）', '- **Status：** shipped')
    events, errors = _parse_fixture(check, tmp_path / 'illegal', _archive_index(), illegal)
    _archive_records(check, events, errors)
    assert any('shipped' in e for e in errors), errors
    # 无归属的 Status 行：既不是该事件索引声明的原状态，也不在任一显式事件块内。
    orphan = '- **Status：** completed（无处归属）\n' + _archive_text()
    events, errors = _parse_fixture(check, tmp_path / 'orphan', _archive_index(), orphan)
    _archive_records(check, events, errors)
    assert any('归属' in e and '第 1 行' in e or '归属' in e and ':1：' in e for e in errors), errors
    # 索引说 h2 P36 原题无 Status，归档却出现了结构化 Status。
    added = _archive_text().replace('验收结论，无机器 Status。', '- **Status：** completed\n验收结论，无机器 Status。')
    events, errors = _parse_fixture(check, tmp_path / 'no-status', _archive_index(), added)
    _archive_records(check, events, errors)
    assert any('h2-p36-materials' in e for e in errors), errors


def test_wrong_index_target_cannot_reuse_another_events_title_or_status(tmp_path):
    """索引把事件定位改到同文件另一个真实存在锚点：标题/状态归属校验必须报错。"""
    check = _module()
    text = _archive_index().replace('a.md#ev-p116-delta', 'a.md#ev-p116-release')
    events, errors = _parse_fixture(check, tmp_path, text, _archive_text())
    assert errors == []
    _archive_records(check, events, errors)
    assert any('ev-p116-delta' in e and 'ev-p116-release' in e and '锚点' in e for e in errors), errors


def test_history_archive_is_read_once_and_parsed_anchor_set_reused(tmp_path, monkeypatch):
    check = _module()
    events, errors = _parse_fixture(check, tmp_path, _archive_index(), _archive_text())
    assert errors == []
    reads: list[str] = []
    original_read = check.read
    def counting_read(path):
        reads.append(Path(path).name)
        return original_read(path)
    monkeypatch.setattr(check, 'read', counting_read)
    archives: dict = {}
    check.check_history_index_links(events, errors, archives)
    check.check_history_archive_records(events, errors, archives)
    assert errors == [], errors
    # 四个事件共用一份归档：两个检查各做一遍时也只读取一次，锚点集合来自同一次解析。
    assert reads == ['a.md'], reads
    assert set(archives) == {'a.md'}


def test_missing_explicit_event_id_reference_detected(tmp_path):
    check = _module()
    doc = tmp_path / 'doc.md'
    doc.write_text('参见 ev-p116-release。\n另见 ev-p999-ghost 与 `ev-p998-ghost` 与 [定位](docs/status.md#ev-p999-ghost)。\n', encoding='utf-8')
    events, errors = _parse_fixture(check, tmp_path / 'fixture', _archive_index(), _archive_text())
    assert errors == []
    before = len(errors)
    check.check_event_id_refs(events, errors, docs=[doc])
    new = errors[before:]
    assert len(new) == 3, new
    assert all('ev-p999-ghost' in e or 'ev-p998-ghost' in e for e in new), new
    assert not any('ev-p116-release' in e for e in new), new


def test_relative_links_and_explicit_anchors_in_current_docs(tmp_path):
    check = _module()
    target = tmp_path / 'target.md'
    target.write_text('# 目标\n\n## 现行 验证\n\n<a id="explicit-anchor"></a>\n\n正文。\n', encoding='utf-8')
    doc = tmp_path / 'guide.md'
    good = (
        '## 本文标题\n\n'
        '[标题锚点](target.md#现行-验证) · [显式锚点](target.md#explicit-anchor) · '
        '[文件](target.md) · [自锚点](#本文标题)\n'
        '外部链接 [官网](https://example.invalid/nope.md#x) 不按本地路径检查。\n'
        '代码里的例子：`[示例](missing.md)` 不当作真实链接。\n'
    )
    doc.write_text(good, encoding='utf-8')
    errors: list[str] = []
    check.check_maintained_links(errors, docs=[doc, target])
    assert errors == [], errors
    doc.write_text(
        '[不存在文件](gone.md)\n'
        '[不存在标题锚点](target.md#没有这个标题)\n'
        '[不存在显式锚点](target.md#explicit-missing)\n',
        encoding='utf-8',
    )
    errors = []
    check.check_maintained_links(errors, docs=[doc, target])
    assert any('guide.md:1' in e and 'gone.md' in e for e in errors), errors
    assert any('guide.md:2' in e and '没有这个标题' in e for e in errors), errors
    assert any('guide.md:3' in e and 'explicit-missing' in e for e in errors), errors
    assert len(errors) == 3, errors


def test_archive_status_continuation_drift_and_unanchored_status_detected(tmp_path):
    check = _module()
    index = '\n'.join([
        '# 历史索引（合成测试夹具）',
        '## 三、有 M/P 编号的里程碑与历史事件',
        '| 原编号 / 事件标识 | 标题 | 原Status | 定位 | 说明 |',
        '| --- | --- | --- | --- | --- |',
        _event_row('P112', 'ev-p112-pm-records', 'P112 — 记录组', 'completed'),
        _event_row('P112', 'ev-p112-settings-review', 'P112 — 设置复核', 'partial'),
        '## 四、九组重复编号：各业务事件分别保留',
        _dup_row('P112', ('ev-p112-pm-records', 'P112 — 记录组', 'completed'),
                 ('ev-p112-settings-review', 'P112 — 设置复核', 'partial')),
    ])
    good = [
        '<a id="ev-p112-pm-records"></a>',
        '### P112 — 记录组',
        '<a id="ev-p112-settings-review"></a>',
        '### P112 — 设置复核',
        '- **Status：** partial',
        '<a id="ev-p112-pm-records-status"></a>',
        '- **Status：** completed',
    ]
    # 续属锚点把后面的 Status 明确写给记录组；改成 partial 必须与索引 completed 冲突。
    drifted = '\n'.join(good).replace('<a id="ev-p112-pm-records-status"></a>\n- **Status：** completed', '<a id="ev-p112-pm-records-status"></a>\n- **Status：** partial')
    events, errors = _parse_fixture(check, tmp_path / 'drift', index, drifted)
    assert errors == []
    _archive_records(check, events, errors)
    assert any('ev-p112-pm-records' in e and 'partial' in e and 'completed' in e for e in errors), errors
    assert not any('ev-p112-settings-review' in e for e in errors), errors
    # 改走续属锚点：设置组无处归属，必须检出，而不能被记录组的 Status 吞掉。
    orphan = '\n'.join(good).replace('<a id="ev-p112-settings-review"></a>\n', '')
    orphan = orphan.replace('<a id="ev-p112-pm-records-status"></a>\n- **Status：** completed', '- **Status：** completed')
    events, errors = _parse_fixture(check, tmp_path / 'orphan', index, orphan)
    _archive_records(check, events, errors)
    assert any('ev-p112-settings-review' in e and '找不到' in e for e in errors), errors
    # 两个不同事件把定位指向同一显式锚点：归档比对必须报归属不唯一，不能任意取一块。
    events, errors = _parse_fixture(check, tmp_path / 'dup', index, '\n'.join(good))
    assert errors == []
    events['ev-p112-settings-review']['target'] = 'a.md#ev-p112-pm-records'
    _archive_records(check, events, errors)
    assert any('ev-p112-settings-review' in e and 'ev-p112-pm-records' in e and '同一显式锚点' in e for e in errors), errors

def test_archive_records_detect_duplicate_explicit_anchor_and_missing_heading(tmp_path):
    check = _module()
    archive = _archive_text()
    duplicate = archive.replace('<a id="ev-p116-delta"></a>', '<a id="ev-p116-release"></a>\n<a id="ev-p116-delta"></a>')
    events, errors = _parse_fixture(check, tmp_path / 'anchor', _archive_index(), duplicate)
    _archive_records(check, events, errors)
    assert any('ev-p116-release' in e and '重复' in e for e in errors), errors
    # 同号多事件：索引说两个真实事件，归档却把它改成只有一条标题/锚点块。
    no_heading = archive.replace('### P36 — 自由尺寸（h3）\n', '')
    events, errors = _parse_fixture(check, tmp_path / 'heading', _archive_index(), no_heading)
    _archive_records(check, events, errors)
    assert any('ev-p36' in e and '找不到原标题' in e for e in errors), errors

def test_current_structured_status_conflict_on_explicit_event_detected(tmp_path):
    check = _module()
    features = tmp_path / 'features.md'
    limitations = tmp_path / 'limitations.md'
    features.write_text('- **Status：** completed — 事件 ev-p116-release\n- **Status：** partial — 事件 ev-p116-delta\n', encoding='utf-8')
    limitations.write_text('普通自然语言：已完成 ev-p116-release？不算状态字段。\n', encoding='utf-8')
    old_cur, old_other = check.CURRENT_STATUS_DOCS, check.OTHER_DOCS
    check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = [features, limitations], []
    try:
        errors: list[str] = []
        check.check_current_state_refs(errors)
        assert errors == [], errors  # 不同事件各自状态；自然语言不当字段
        limitations.write_text('- **Status：** partial — 事件 ev-p116-release\n', encoding='utf-8')
        errors = []
        check.check_current_state_refs(errors)
        assert len(errors) == 1 and 'ev-p116-release' in errors[0] and 'completed' in errors[0] and 'partial' in errors[0], errors
    finally:
        check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = old_cur, old_other


def test_entry_last_checked_cannot_lag_child_current_record_date(tmp_path):
    check = _module()
    status = tmp_path / 'status.md'
    features = tmp_path / 'features.md'
    limits = tmp_path / 'limitations.md'
    status.write_text('# 当前状态\n\n最后核对：2026-12-20\n', encoding='utf-8')
    features.write_text('# 功能\n\n最后核对：2026-12-21\n', encoding='utf-8')
    limits.write_text('# 限制\n\n最后核对：2026-12-20\n', encoding='utf-8')
    old_status, old_cur = check.STATUS_FILE, check.CURRENT_STATUS_DOCS
    check.STATUS_FILE, check.CURRENT_STATUS_DOCS = status, [status, features, limits]
    try:
        errors: list[str] = []
        check.check_last_checked(errors)
        assert any('status.md' in e and '2026-12-21' in e for e in errors), errors
        status.write_text('# 当前状态\n\n最后核对：2026-12-21\n', encoding='utf-8')
        errors = []
        check.check_last_checked(errors)
        assert errors == [], errors
    finally:
        check.STATUS_FILE, check.CURRENT_STATUS_DOCS = old_status, old_cur

def test_product_and_terminology_docs_are_in_scope_for_current_references():
    check = _module()
    assert check.TERMINOLOGY_FILE in check.OTHER_DOCS
    assert check.PRODUCT_DIR / 'decisions.md' in check.PRODUCT_DOCS
    assert check._doc_label(check.PRODUCT_DIR / 'decisions.md') in {check._doc_label(p) for p in check._current_and_other_docs()}
    assert check._doc_label(check.TERMINOLOGY_FILE) in {check._doc_label(p) for p in check._current_and_other_docs()}

def test_the_repository_docs_are_consistent():
    """整份检查必须通过。"""
    check = _module()
    assert check.main() == 0

# ---- B3 收尾：归档反向核对、同文档锚点与统一 Status 结构 ----


def _reverse_archive_text():
    return '\n'.join(
        [
            '<a id="ev-p116-release"></a>',
            '### P116 — 发布',
            '- **Status：** completed',
            '<a id="ev-p116-delta"></a>',
            '### P116 — 增量',
            'Status: partial',
            '<a id="h2-p36-materials"></a>',
            '## P36 — 材料解析',
            '验收结论，无机器 Status。',
            '<a id="ev-p36"></a>',
            '### P36 — 自由尺寸',
            'Status: completed',
            '<a id="h2-p38-image-delivery"></a>',
            '## P38 — 图片交付',
            '验收结论，无机器 Status。',
            '<a id="h2-p68-third-party-compliance"></a>',
            '## P68 — 第三方合规',
            '验收结论，无机器 Status。',
            '<a id="ev-p97"></a>',
            '### P97 — 设置页视觉修复',
            '- **Status：** completed',
            '',
        ]
    )


def _reverse_index():
    return '\n'.join(
        [
            '# 历史索引（合成测试夹具）',
            '## 三、有 M/P 编号的里程碑与历史事件',
            '| 原编号 / 事件标识 | 标题 | 原Status | 定位 | 说明 |',
            '| --- | --- | --- | --- | --- |',
            _event_row('P116', 'ev-p116-release', 'P116 — 发布', 'completed'),
            _event_row('P116', 'ev-p116-delta', 'P116 — 增量', 'partial'),
            _event_row('P36', 'h2-p36-materials', 'P36 — 材料解析', None),
            _event_row('P36', 'ev-p36', 'P36 — 自由尺寸', 'completed'),
            _event_row('P38', 'h2-p38-image-delivery', 'P38 — 图片交付', None),
            _event_row('P68', 'h2-p68-third-party-compliance', 'P68 — 第三方合规', None),
            _event_row('P97', 'ev-p97', 'P97 — 设置页视觉修复', 'completed'),
            '## 四、九组重复编号：各业务事件分别保留',
            _dup_row('P116', ('ev-p116-release', 'P116 — 发布', 'completed'),
                     ('ev-p116-delta', 'P116 — 增量', 'partial')),
            '',
        ]
    )


def _reverse_errors(check, tmp_path, index, archive):
    events, errors = _parse_fixture(check, tmp_path, index, archive)
    _archive_records(check, events, errors)
    return events, errors


def test_reverse_history_index_preserves_duplicates_levels_no_status_and_alternates(tmp_path):
    check = _module()
    events, errors = _reverse_errors(check, tmp_path, _reverse_index(), _reverse_archive_text())
    assert errors == [], errors
    assert [events[eid]['original_id'] for eid in ('ev-p116-release', 'ev-p116-delta')] == ['P116', 'P116']
    assert [events[eid]['original_id'] for eid in ('h2-p36-materials', 'ev-p36')] == ['P36', 'P36']
    assert events['h2-p36-materials']['status'] is None and events['h2-p38-image-delivery']['status'] is None
    index = '\n'.join(
        [
            '# 历史索引（合成测试夹具）',
            '## 三、有 M/P 编号的里程碑与历史事件',
            _event_row('P112', 'ev-p112-pm-records', 'P112 — 记录组', 'completed'),
            _event_row('P112', 'ev-p112-settings-review', 'P112 — 设置复核', 'partial'),
            '## 四、九组重复编号：各业务事件分别保留',
            _dup_row('P112', ('ev-p112-pm-records', 'P112 — 记录组', 'completed'),
                     ('ev-p112-settings-review', 'P112 — 设置复核', 'partial')),
            '',
        ]
    )
    archive = '\n'.join(
        [
            '<a id="ev-p112-pm-records"></a>',
            '### P112 — 记录组',
            '<a id="ev-p112-settings-review"></a>',
            '### P112 — 设置复核',
            '- **Status：** partial',
            '<a id="ev-p112-pm-records-status"></a>',
            '- **Status：** completed',
            '',
        ]
    )
    events, errors = _reverse_errors(check, tmp_path / 'interleaved', index, archive)
    assert errors == [], errors


def test_reverse_history_index_detects_deleted_archive_row_or_renumbered_original(tmp_path):
    check = _module()
    lines = _reverse_index().splitlines()
    for number, event_id in [
        ('P36', 'h2-p36-materials'),
        ('P38', 'h2-p38-image-delivery'),
        ('P68', 'h2-p68-third-party-compliance'),
    ]:
        index = '\n'.join(line for line in lines if not line.startswith(f'| {number} / `{event_id}` |'))
        events, errors = _reverse_errors(check, tmp_path / number, index, _reverse_archive_text())
        assert event_id not in events
        assert any('a.md' in e and event_id in e and '没有保留' in e for e in errors), (number, errors)
    index = _reverse_index().replace('| P97 / `ev-p97` |', '| P99999 / `ev-p97` |')
    events, errors = _reverse_errors(check, tmp_path / 'renumber', index, _reverse_archive_text())
    assert events['ev-p97']['original_id'] == 'P99999'
    assert any('a.md' in e and 'P97' in e and 'P99999' in e and '原编号' in e for e in errors), errors


def test_same_document_fragments_use_heading_and_explicit_anchors(tmp_path):
    check = _module()
    doc = tmp_path / 'guide.md'
    doc.write_text(
        '# 本文标题\n\n<a id="explicit-here"></a>\n\n## 正确 章节\n\n'
        '[标题](#正确-章节) · [显式](#explicit-here) · [外链](https://example.invalid/a#b)\n'
        '`[内联示例](#不存在-内联)` · [目标](target.md#标题)\n'
        '```md\n[围栏示例](#不存在-围栏)\n```\n'
        '[不存在标题](#不存在章节) · [不存在显式](#explicit-missing)\n',
        encoding='utf-8',
    )
    target = tmp_path / 'target.md'
    target.write_text('# 标题\n', encoding='utf-8')
    errors: list[str] = []
    check.check_maintained_links(errors, docs=[doc, target])
    assert len(errors) == 2, errors
    assert any('guide.md:12' in e and '不存在章节' in e for e in errors), errors
    assert any('guide.md:12' in e and 'explicit-missing' in e for e in errors), errors
    assert not any('内联' in e or '围栏' in e or '外链' in e for e in errors), errors


def test_setup_same_document_heading_link_passes_and_bad_section_fails(tmp_path):
    check = _module()
    setup = REPO / 'docs' / 'SETUP.md'
    good = setup.read_text(encoding='utf-8')
    assert '[模型调用与验证边界](#模型调用与验证边界)' in good
    errors: list[str] = []
    check.check_maintained_links(errors, docs=[setup])
    assert errors == [], errors
    repo_copy = tmp_path / 'repo'
    (repo_copy / 'docs').mkdir(parents=True)
    (repo_copy / 'scripts' / 'tests').mkdir(parents=True)
    for name in ('check_selection_rules.py', 'select_checks.py'):
        (repo_copy / 'scripts' / name).write_text('', encoding='utf-8')
    (repo_copy / 'scripts' / 'tests' / 'test_select_checks.py').write_text('', encoding='utf-8')
    bad = repo_copy / 'docs' / 'SETUP.md'
    bad.write_text(good.replace('#模型调用与验证边界)', '#不存在的模型章节)'), encoding='utf-8')
    errors = []
    check.check_maintained_links(errors, docs=[bad])
    assert errors and all('不存在的模型章节' in e and 'SETUP.md:' in e for e in errors), errors


def test_current_status_fenced_examples_ignored_but_plain_and_list_values_checked(tmp_path):
    check = _module()
    doc = tmp_path / 'features.md'
    text = '\n'.join([
        '- **Status：** completed（真实）',
        'Status: active',
        '```md',
        '- **Status：** shipped（围栏示例）',
        'Status: completed',
        '- Status: bogus',
        '```',
        '~~~',
        'Status: shipped',
        '~~~',
        'Status: shipped（围栏外非法普通行）',
        '- Status: bogus（围栏外非法列表项）',
        '',
    ])
    errors = _current_status_errors(check, doc, text)
    assert len(errors) == 2 and 'features.md:11' in errors[0] and 'shipped' in errors[0], errors
    assert 'features.md:12' in errors[1] and 'bogus' in errors[1], errors


def test_current_status_refs_ignore_fenced_examples_and_keep_real_conflicts(tmp_path):
    check = _module()
    features = tmp_path / 'features.md'
    limits = tmp_path / 'limitations.md'
    features.write_text(
        'Status: completed — 事件 ev-p116-release\n- Status: partial — 事件 ev-p116-delta\n'
        '```\n- **Status：** partial — 事件 ev-p116-release\n- **Status：** shipped — 事件 ev-p116-release\n```\n',
        encoding='utf-8',
    )
    limits.write_text('自然语言提及 ev-p116-release 已完成，不是 Status 字段。\n', encoding='utf-8')
    old_cur, old_other = check.CURRENT_STATUS_DOCS, check.OTHER_DOCS
    check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = [features, limits], []
    try:
        errors: list[str] = []
        check.check_current_state_refs(errors)
        check.check_current_status_values(errors)
        assert errors == [], errors
        limits.write_text('Status: partial — 事件 ev-p116-release\n', encoding='utf-8')
        check.check_current_state_refs(errors)
        assert len(errors) == 1 and 'ev-p116-release' in errors[0] and 'completed' in errors[0] and 'partial' in errors[0], errors
    finally:
        check.CURRENT_STATUS_DOCS, check.OTHER_DOCS = old_cur, old_other


def test_archive_orphan_plain_and_list_status_detected_but_fenced_status_ignored(tmp_path):
    check = _module()
    valid_plain = _archive_text().replace('- **Status：** completed（定向验证）', 'Status: completed')
    events, errors = _parse_fixture(check, tmp_path / 'plain-ok', _archive_index(), valid_plain)
    _archive_records(check, events, errors)
    assert errors == [], errors
    for mode, orphan, expect_orphan in [
        ('plain', 'Status: completed（无归属普通行）', True),
        ('list', '- Status: completed（无归属列表项）', True),
        ('fenced-outside', '```md\nStatus: completed（示例）\n- **Status：** shipped（示例）\n```', False),
    ]:
        archive = '\n'.join([orphan, '', _archive_text()])
        events, errors = _parse_fixture(check, tmp_path / mode, _archive_index(), archive)
        _archive_records(check, events, errors)
        if expect_orphan:
            assert any('a.md:1' in e and '找不到明确归属' in e for e in errors), (mode, errors)
            assert not any('冲突' in e for e in errors), (mode, errors)
        else:
            assert errors == [], (mode, errors)
    archive = _archive_text().replace(
        '- **Status：** completed（定向验证）',
        'Status: completed\n```md\n- **Status：** shipped（示例）\n```',
    )
    events, errors = _parse_fixture(check, tmp_path / 'fenced-in-block', _archive_index(), archive)
    _archive_records(check, events, errors)
    assert errors == [], errors
    archive = _archive_text().replace('partial（历史边界）', 'shipped（真实非法）', 1)
    events, errors = _parse_fixture(check, tmp_path / 'invalid-plain', _archive_index(), archive)
    _archive_records(check, events, errors)
    assert any('shipped' in e for e in errors), errors
