"""A1：数据库迁移历史的完整性保护（测试层，不触碰运行时迁移实现）。

保护对象：导入完成后的最终 ``agent.storage.schema.MIGRATIONS``。这一点很关键：
独立模块贡献的 MIGRATION 值（例如 44/46/47/49/50/52/53/55/57/59/61/63/65/69/77/79/81/83/85/87）、
schema 内拼接的补偿迁移（36/38/40/43/45/48/51/58/.../94）在运行时是同一份最终序列的条目；
只比对 schema.py 源码会漏看模块内 SQL 或运行时补偿链的实际结果。

Golden 是对真实 Python 导入结果取得的冻结真值，不由测试或静态源码推算生成；普通测试只读取
Golden 并与本次运行时最终 MIGRATIONS 比对。运行时条目已在导入/去重阶段确定，不能用手抄
的拼接公式替代真实导入。当前基线为 89 条、最高登记版本 94、最终 SQL 总数 4107。

Golden 是 ``tests/fixtures/migrations_golden.json``：来源是不可变 Git 基线
2bcef72ef2ee47fa81c60d1a887462a3f6f1ee2b 下的最终 MIGRATIONS，按原始条目顺序与原始 SQL 语句
顺序逐条冻结版本号、SQL 数量、每条 SQL 的 SHA-256、整条迁移内容摘要。Golden 只读；
本模块没有任何写文件/生成摘要的代码路径，断言失败只报告定位信息，不自动重生成。

规范化刻意保守：只把每条 SQL 字符串里的 CRLF 转成 LF。别的空白（含缩进、尾随空白、
SQL 内部的空格/换行）、字符串字面量、大小写、SQL 语句边界和顺序一律原样参与摘要。
因此纯 LF/CRLF 差异等价，其余任何字节变化都会检出。

未来合法追加：在 MIGRATIONS 末尾增加合法的新迁移本来就能通过（Golden 只冻结旧前缀；
新增条目还需满足版本唯一且严格递增、非空、位于末尾）。当前不应新增数据库迁移。
把新迁移纳入冻结范围是独立的受审阅基准更新：由维护者按测试末尾说明，在不可变提交上
导出新的 Golden 并审查差异后提交；普通测试运行绝不改写 Golden，也不放过已冻结历史的漂移。

只读 fixture 与纯内存样本，不需要真数据库、模型、凭据或外部服务。失败信息只含版本、位置、
问题类型与 SHA-256，不回显 SQL 正文。
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest


GOLDEN_PATH = Path(__file__).resolve().parent / "fixtures" / "migrations_golden.json"
BASELINE_COMMIT = "2bcef72ef2ee47fa81c60d1a887462a3f6f1ee2b"

# Golden 文件是受审阅的版本化基准数据，不是测试生成的缓存。这里额外钉住其规范化指纹，
# 防止有人为了“让测试变绿”顺手放宽基准。调整基准时两者必须在同一个审阅提交中更新。
GOLDEN_CANONICAL_SHA256 = "88458bedaef232d072bde8e655d2e7083775671ba366ec37821737d2355780d1"

# 基线最终登记事实（不是把最高版本号当条目数）。
BASELINE_ENTRY_COUNT = 89
BASELINE_HIGHEST_VERSION = 94
# 以基线不可变提交下真实 Python 导入的最终 MIGRATIONS 为准（不取源码静态求值）。
# 运行时补偿链已由真实导入/去重决定；78–94 的偶数补偿号与粗略拼接条数不同。
BASELINE_STATEMENT_COUNT = 4107
LEGAL_HISTORICAL_GAPS = (26, 27, 28, 54, 56)

# 失败报告只给出问题版本/位置，SQL 正文始终不进断言消息。


def _canonical_json(value) -> str:
    """确定性 JSON：键排序、无多余空白、保留非 ASCII 原文（UTF-8）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_sql(sql: str) -> str:
    """保守规范化：仅 LF/CRLF 等价，不删 SQL 内部空格、不改字面量。"""
    return sql.replace("\r\n", "\n")


def _load_golden() -> dict:
    # 只读打开；不缓存、不写回、不调用任何生成器。
    with GOLDEN_PATH.open("r", encoding="utf-8", newline="") as stream:
        return json.load(stream)


def _copy_current() -> list[tuple[int, list[str]]]:
    """取最终导入后的 MIGRATIONS 的独立内存副本；样本操作不会触达真实对象。"""
    from agent.storage.schema import MIGRATIONS

    return [(int(version), [str(sql) for sql in statements]) for version, statements in copy.deepcopy(MIGRATIONS)]


def _describe_entry(version: int, statements: list[str]) -> dict:
    normalized = [_normalize_sql(sql) for sql in statements]
    return {
        "version": int(version),
        "statement_count": len(normalized),
        "statement_digests": [_sha256(sql) for sql in normalized],
        "content_sha256": _sha256(_canonical_json([int(version), normalized])),
    }



def _compare_entries(expected: dict, actual: dict) -> list[str]:
    """报告一条冻结迁移的变化类型；版本号 + 内容摘要能定位到具体条目。"""
    version = expected["version"]
    issues: list[str] = []
    if actual["content_sha256"] == expected["content_sha256"]:
        return issues
    expected_sql = expected["statement_digests"]
    actual_sql = actual["statement_digests"]
    if len(actual_sql) != len(expected_sql):
        issues.append(f"SQL 语句数量变化：期望 {len(expected_sql)}，实际 {len(actual_sql)}（版本 {version}）")
    # 同一迁移内的顺序检查：集合相同但序列不同，明确报「SQL 顺序变化」。
    if len(actual_sql) == len(expected_sql) and actual_sql != expected_sql and sorted(actual_sql) == sorted(expected_sql):
        first = next(i for i, (old, new) in enumerate(zip(expected_sql, actual_sql)) if old != new)
        issues.append(f"SQL 顺序变化：版本 {version} 的第 {first + 1} 条语句不再位于原位置（摘要 {actual_sql[first][:16]}…）")
    changed = [i + 1 for i, (old, new) in enumerate(zip(expected_sql, actual_sql)) if old != new]
    if changed and not any(issue.startswith("SQL 顺序变化") for issue in issues):
        # 仅报告位置/数量，不回显 SQL；位置足以定位到被改语句。
        preview = "、".join(str(i) for i in changed[:8])
        more = " 等" if len(changed) > 8 else ""
        issues.append(f"SQL 内容变化：版本 {version} 的第 {preview}{more} 条语句摘要不再匹配 Golden")
    if not issues:
        issues.append(f"迁移内容摘要变化：版本 {version}（期望 {expected['content_sha256'][:16]}…，实际 {actual['content_sha256'][:16]}…）")
    return issues


def _history_issues(golden: dict, migrations: list[tuple[int, list[str]]]) -> list[str]:
    """检查历史完整匹配 Golden 前缀，并返回可读的问题类型列表（实际失败由调用方断言）。"""
    frozen = golden["migrations"]
    issues: list[str] = []
    expected_versions = [int(item["version"]) for item in frozen]
    actual_versions = [int(version) for version, _ in migrations]
    expected_set = set(expected_versions)

    # 1) 重复版本号：任何位置重复都拒绝。
    duplicates = sorted({v for v in actual_versions if actual_versions.count(v) > 1})
    if duplicates:
        issues.append(f"版本号重复：{duplicates}")

    # 2) 删除/改号导致冻结版本不在最终序列：明确报缺失的版本与冻结位置。
    absent = [v for v in expected_versions if v not in actual_versions]
    if absent:
        detail = "、".join(f"版本 {v}（冻结位置 {expected_versions.index(v)}）" for v in absent[:8])
        more = " 等" if len(absent) > 8 else ""
        issues.append(f"历史条目缺失：{detail}{more}")

    # 3) 冻结前缀内出现未冻结版本：插入/改号；不靠按版本号排序来掩盖。
    window = min(len(frozen), len(actual_versions))
    unexpected = [
        (position, actual_versions[position], expected_versions[position])
        for position in range(window)
        if actual_versions[position] not in expected_set
    ]
    for position, actual_version, expected_version in unexpected[:8]:
        issues.append(
            f"历史前缀被插入/改号：位置 {position} 期望版本 {expected_version}，实际为未冻结版本 {actual_version}"
        )
    if len(unexpected) > 8:
        issues.append(f"历史前缀另有 {len(unexpected) - 8} 个未冻结版本占位")

    # 4) 结构完整但位置互换/重排：缺少、插入、重复均已排除后，首个位置偏差即重排。
    if not absent and not unexpected and not duplicates:
        for position, (expected_version, actual_version) in enumerate(zip(expected_versions, actual_versions[: len(frozen)])):
            if expected_version != actual_version:
                issues.append(
                    f"历史条目顺序变化：位置 {position} 期望版本 {expected_version}，实际为冻结版本 {actual_version}"
                )
                break
    # 5) 内容完整性：冻结位置上的版本号与 Golden 一致时，逐条比较 SQL 数量/顺序/摘要。
    structural = bool(issues)
    for position, expected in enumerate(frozen):
        if position >= len(migrations):
            break
        actual_version, statements = migrations[position]
        if actual_version != expected["version"]:
            continue
        actual = _describe_entry(actual_version, statements)
        for message in _compare_entries(expected, actual):
            if structural and message.startswith("迁移内容摘要变化"):
                continue
            issues.append(message)

    # 6) 只有冻结前缀本身完整匹配时才检查尾部（否则错位内容会伪装成尾部新增/重复）。
    for position in range(window):
        if actual_versions[position] != expected_versions[position]:
            return issues

    tail = migrations[len(frozen):]
    if tail:
        prior_versions = set(expected_versions)
        last_version = expected_versions[-1] if expected_versions else None
        for offset, (version, statements) in enumerate(tail):
            position = len(frozen) + offset
            if version in prior_versions:
                issues.append(f"版本号重复：新增尾部位置 {position} 的版本 {version} 与历史版本冲突")
            if last_version is not None and version <= last_version:
                issues.append(
                    f"新增尾部的版本号未严格递增：位置 {position} 的版本 {version} <= 前一版本 {last_version}"
                )
            if not statements or any(not isinstance(sql, str) or not sql.strip() for sql in statements):
                issues.append(f"新增尾部含空迁移或空 SQL：位置 {position}，版本 {version}")
            last_version = version
            prior_versions.add(version)
    return issues


def _assert_history_clean(golden: dict, migrations: list[tuple[int, list[str]]]) -> None:
    issues = _history_issues(golden, migrations)
    assert not issues, "迁移历史完整性检查失败：\n" + "\n".join(issues)


def _mutated_current() -> list[tuple[int, list[str]]]:
    return _copy_current()


# ---------------------------------------------------------------------------
# 基线事实 / Golden 自身完整性
# ---------------------------------------------------------------------------


def test_golden_fixture_is_reviewed_and_self_consistent():
    golden = _load_golden()
    fingerprint = _sha256(_canonical_json(golden))
    assert fingerprint == GOLDEN_CANONICAL_SHA256, (
        "Golden 基准文件被非审阅改动（基准更新须独立评审并同步更新指纹；测试禁止自动重写）",
        {"expected": GOLDEN_CANONICAL_SHA256, "actual": fingerprint},
    )
    assert golden["source_commit"] == BASELINE_COMMIT
    assert golden["format"] == 1
    assert golden["entry_count"] == len(golden["migrations"]) == BASELINE_ENTRY_COUNT
    assert golden["highest_version"] == BASELINE_HIGHEST_VERSION
    assert golden["statement_count"] == sum(m["statement_count"] for m in golden["migrations"]) == BASELINE_STATEMENT_COUNT
    versions = [m["version"] for m in golden["migrations"]]
    assert [m["position"] for m in golden["migrations"]] == list(range(len(versions)))
    assert versions == sorted(set(versions))
    for entry in golden["migrations"]:
        assert entry["statement_count"] == len(entry["statement_digests"])
        assert all(len(d) == 64 and set(d) <= set("0123456789abcdef") for d in entry["statement_digests"])
        assert len(entry["content_sha256"]) == 64
    gaps = sorted(set(range(1, BASELINE_HIGHEST_VERSION + 1)) - set(versions))
    assert tuple(gaps) == LEGAL_HISTORICAL_GAPS


def test_real_final_migrations_match_frozen_history():
    """当前完整最终 MIGRATIONS 必须完整匹配 2bcef72 的冻结前缀。"""
    golden = _load_golden()
    migrations = _mutated_current()  # 独立内存副本，仅用于校验；生产 MIGRATIONS 只读。
    _assert_history_clean(golden, migrations)


def test_real_final_migrations_registration_facts_and_additional_guards():
    """登记形态：至少包含冻结基线；版本唯一递增、非空；合法断号保留；运行时常量收敛。

    不断言当前条目数/最高号恰好等于基线：合法的未来末尾追加应能通过保护，
    不必为了测试变绿先更新 Golden（新条目进入冻结范围是独立的人工评审）。
    """
    from agent.storage.schema import COMPENSATION_VERSION, MIGRATIONS, SCHEMA_VERSION

    golden = _load_golden()
    versions = [int(version) for version, _ in MIGRATIONS]
    assert len(versions) >= golden["entry_count"], "最终登记条目数少于冻结基线"
    assert len(set(versions)) == len(versions), "最终导入存在重复版本号"
    assert versions == sorted(versions), "最终导入版本号未严格递增"
    assert max(versions) >= golden["highest_version"], "最高登记版本低于冻结基线"
    assert SCHEMA_VERSION == max(versions), "SCHEMA_VERSION 必须收敛到最高登记版本"
    assert COMPENSATION_VERSION == max(versions), "补偿入口必须等于最高登记版本"
    gaps = sorted(set(range(1, golden["highest_version"] + 1)) - set(versions))
    assert tuple(gaps) == LEGAL_HISTORICAL_GAPS, "合法历史断号集合发生变化"
    assert all(statements and all(sql.strip() for sql in statements) for _, statements in MIGRATIONS)


# ---------------------------------------------------------------------------
# 反例 / 验收（只操作内存副本；每个样本先证明自身的变异确实生效，再由真实保护失败）
# ---------------------------------------------------------------------------


def _changed_text(text: str) -> str:
    """给语句加一个可感知的尾部空格（不删空格、不改关键字；确保摘要必然改变）。"""
    return text + " "


def _sample_modify_early() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    index = next(i for i, (version, _) in enumerate(sample) if version == 1)
    statements = sample[index][1]
    original = statements[0]
    statements[0] = _changed_text(original)
    assert statements[0] != original and _normalize_sql(statements[0]) != _normalize_sql(original)
    return sample


def _sample_modify_recent() -> list[tuple[int, list[str]]]:
    """修改较新的普通历史迁移 93（历史消息分页索引），不靠末尾补偿 94 检出。"""
    sample = _mutated_current()
    index = next(i for i, (version, _) in enumerate(sample) if version == 93)
    statements = sample[index][1]
    original = statements[-1]
    assert "idx_messages_fragment_created_id" in original
    statements[-1] = _changed_text(original)
    assert statements[-1] != original
    return sample


def _sample_modify_independent_module_value() -> list[tuple[int, list[str]]]:
    """修改独立模块贡献到最终序列的值（迁移 69 = migration_p3_d.MIGRATION[1]）。"""
    sample = _mutated_current()
    index = next(i for i, (version, _) in enumerate(sample) if version == 69)
    statements = sample[index][1]
    original = statements[0]
    statements[0] = _changed_text(original)
    assert statements[0] != original
    return sample


def _sample_modify_compensation() -> list[tuple[int, list[str]]]:
    """修改补偿迁移 94 的独立语句，而非其继承来的历史前缀。"""
    sample = _mutated_current()
    index = next(i for i, (version, _) in enumerate(sample) if version == 94)
    statements = sample[index][1]
    original = statements[-1]
    assert "idx_messages_fragment_created_id" in original
    statements[-1] = _changed_text(original)
    assert statements[-1] != original
    return sample


def _sample_delete_history() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    before = [version for version, _ in sample]
    index = next(i for i, (version, _) in enumerate(sample) if version == 69)
    del sample[index]
    assert len(sample) == len(before) - 1 and 69 not in [version for version, _ in sample]
    return sample


def _sample_reorder_entries() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    first = next(i for i, (version, _) in enumerate(sample) if version == 1)
    second = next(i for i, (version, _) in enumerate(sample) if version == 2)
    before = [version for version, _ in sample]
    sample[first], sample[second] = sample[second], sample[first]
    after = [version for version, _ in sample]
    assert after != before and after[first] == 2 and after[second] == 1
    return sample


def _sample_reorder_sql() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    index = next(i for i, (version, _) in enumerate(sample) if version == 1)
    statements = sample[index][1]
    original = list(statements)
    assert len(statements) >= 2
    statements[0], statements[1] = statements[1], statements[0]
    assert statements != original and sorted(statements) == sorted(original)
    return sample


def _sample_insert_history() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    index = next(i for i, (version, _) in enumerate(sample) if version == 29)
    before = [version for version, _ in sample]
    sample.insert(index, (26, ["SELECT 1"]))
    after = [version for version, _ in sample]
    assert len(after) == len(before) + 1 and after[index] == 26
    return sample


def _sample_duplicate_version() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    index = next(i for i, (version, _) in enumerate(sample) if version == 69)
    before = [version for version, _ in sample]
    sample.insert(index, (69, ["SELECT 1"]))
    after = [version for version, _ in sample]
    assert len(after) == len(before) + 1 and after[index] == 69 and after.count(69) == 2
    return sample


def _sample_future_append() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    before = len(sample)
    highest = max(version for version, _ in sample)
    sample.append((highest + 1, ["SELECT 1"]))
    # 只要求比取样的当前序列多一条：真实合法尾追加若已存在，不必先改 Golden 才能通过。
    assert sample[-1][0] == highest + 1 and len(sample) == before + 1
    return sample


def _sample_crlf_variant() -> list[tuple[int, list[str]]]:
    sample = _mutated_current()
    changed = 0
    for version, statements in sample:
        for statement_index, sql in enumerate(statements):
            if "\n" in sql:
                # 先规范为 LF，再整体换为 CRLF；避免对已有 CRLF 重复插入 \r。
                statements[statement_index] = _normalize_sql(sql).replace("\n", "\r\n")
                changed += 1
    assert changed > 0
    current = _mutated_current()
    assert sample != current, "CRLF 样本必须真的改变原字符串"
    for (version, old_statements), (_, new_statements) in zip(current, sample):
        if not any("\n" in sql for sql in old_statements):
            assert new_statements == old_statements
            continue
        assert old_statements != new_statements, f"版本 {version} 应改变多行语句的行尾"
        assert [_normalize_sql(item) for item in old_statements] == [_normalize_sql(item) for item in new_statements]
    return sample


CASES = [
    ("early", _sample_modify_early, "SQL 内容变化：版本 1"),
    ("newer", _sample_modify_recent, "SQL 内容变化：版本 93"),
    ("module", _sample_modify_independent_module_value, "SQL 内容变化：版本 69"),
    ("compensation", _sample_modify_compensation, "SQL 内容变化：版本 94"),
    ("delete", _sample_delete_history, "历史条目缺失：版本 69"),
    ("entry-order", _sample_reorder_entries, "历史条目顺序变化：位置 0 期望版本 1，实际为冻结版本 2"),
    ("sql-order", _sample_reorder_sql, "SQL 顺序变化：版本 1"),
    ("insert", _sample_insert_history, "历史前缀被插入/改号：位置 25 期望版本 29，实际为未冻结版本 26"),
    ("duplicate", _sample_duplicate_version, "版本号重复：[69]"),
]


@pytest.mark.parametrize("case_id,factory,expected_type", CASES, ids=[case[0] for case in CASES])
def test_mutated_history_in_memory_is_rejected(case_id, factory, expected_type):
    """在内存副本上故意篡改：保护必须确实失败，并指出问题版本与类型。"""
    golden = _load_golden()
    sample = factory()
    issues = _history_issues(golden, sample)
    assert issues, f"{case_id}：内存篡改生效，但保护没有检出（假绿）"
    assert any(expected_type in issue for issue in issues), (
        f"{case_id}：失败信息未指出预期问题类型",
        {"expected_type": expected_type, "actual_categories": issues},
    )
    with pytest.raises(AssertionError) as raised:
        _assert_history_clean(golden, sample)
    message = str(raised.value)
    assert "迁移历史完整性检查失败" in message and expected_type in message
    # 失败信息不能回显 SQL 正文（不泄漏长段无关内容，只保留定位与摘要类别）。
    assert len(message) < 1200, (case_id, len(message))
    assert "CREATE TABLE" not in message and "INSERT OR IGNORE" not in message


@pytest.mark.parametrize(
    "case_id,factory",
    [(case[0], case[1]) for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_restoring_in_memory_copy_passes_again(case_id, factory):
    """篡改后恢复原内存副本，同一保护重新通过（失败来自实际变异，不是偶然恒红）。"""
    golden = _load_golden()
    sample = factory()
    assert _history_issues(golden, sample), f"{case_id}：样本没有触发实际失败"
    sample[0:len(sample)] = _mutated_current()
    assert _history_issues(golden, sample) == []
    _assert_history_clean(golden, sample)
    # 再次篡改仍失败，证明可反复检测。
    assert _history_issues(golden, factory()), f"{case_id}：恢复后的样本再次变异却未检出"


def test_legal_gaps_are_preserved_and_pass():
    """26/27/28（被兄弟分支占用而跳过）与 54/56（历史未登记）仍是合法断号。"""
    golden = _load_golden()
    versions = [version for version, _ in _mutated_current()]
    assert [version for version in LEGAL_HISTORICAL_GAPS if version in versions] == []
    for gap in LEGAL_HISTORICAL_GAPS:
        assert gap not in versions
    # 历史完整性与断号并不冲突：不要求编号连续，只要求已登记条目按原位置/原内容匹配。
    _assert_history_clean(golden, _mutated_current())
    assert _history_issues(golden, _mutated_current()) == []


def test_legal_future_append_passes_and_is_not_added_to_golden():
    """新的合法迁移只能追加在末尾，通过历史保护但不改写 Golden。"""
    golden_before = GOLDEN_PATH.read_bytes()
    golden = _load_golden()
    sample = _sample_future_append()
    issues = _history_issues(golden, sample)
    assert issues == [], issues
    _assert_history_clean(golden, sample)
    # 普通检查不落盘、不自动更新；冻结范围仍是基线 89 条。
    golden_after = _load_golden()
    assert golden_after == golden
    assert GOLDEN_PATH.read_bytes() == golden_before
    assert len(golden_after["migrations"]) == BASELINE_ENTRY_COUNT


@pytest.mark.parametrize(
    "case_id,mutator,expected_type",
    [
        ("tail-duplicate", lambda s: s.append((94, ["SELECT 1"])), "版本号重复"),
        ("tail-not-increasing", lambda s: s.append((93, ["SELECT 1"])), "未严格递增"),
        ("tail-empty-statements", lambda s: s.append((95, [])), "空迁移或空 SQL"),
        ("tail-blank-sql", lambda s: s.append((95, ["   "])), "空迁移或空 SQL"),
    ],
)
def test_illegal_tail_append_is_rejected(case_id, mutator, expected_type):
    golden = _load_golden()
    sample = _mutated_current()
    mutator(sample)
    issues = _history_issues(golden, sample)
    assert any(expected_type in issue for issue in issues), (case_id, issues)


def test_only_lf_crlf_difference_passes():
    """仅把多行语句全部改为 CRLF 的样本必须通过；同一样本再改空格必须失败。"""
    golden = _load_golden()
    sample = _sample_crlf_variant()
    _assert_history_clean(golden, sample)
    # 负对照 1：追加尾部空格（不是换行差异）必须拒绝。
    altered_space = copy.deepcopy(sample)
    index = next(i for i, (version, _) in enumerate(altered_space) if version == 1)
    altered_space[index][1][0] = altered_space[index][1][0] + " "
    space_issues = _history_issues(golden, altered_space)
    assert any("版本 1" in issue for issue in space_issues), space_issues
    # 负对照 2：删掉 SQL 内部缩进空格也必须拒绝（不是宽松的空白归一化）。
    altered_indent = copy.deepcopy(_mutated_current())
    index = next(i for i, (version, _) in enumerate(altered_indent) if version == 1)
    original_sql = altered_indent[index][1][0]
    assert "    CREATE TABLE" in original_sql or "CREATE TABLE" in original_sql
    # 只改第一个缩进副本；规范化的保守性要求不能忽略它。
    altered_indent[index][1][0] = original_sql.replace("\n            ", "\n        ", 1)
    assert altered_indent[index][1][0] != original_sql
    indent_issues = _history_issues(golden, altered_indent)
    assert any("版本 1" in issue for issue in indent_issues), indent_issues


def test_legal_adjacent_changes_pass():
    """相邻的合法变化不误报：未来尾追加相邻两条，或仅 CRLF 差异共存，都应通过。"""
    golden = _load_golden()
    sample = _mutated_current()
    highest = max(version for version, _ in sample)
    sample.append((highest + 1, ["SELECT 1"]))
    sample.append((highest + 2, ["SELECT 2"]))
    for _, statements in sample:
        for i, sql in enumerate(statements):
            statements[i] = _normalize_sql(sql).replace("\n", "\r\n")
    _assert_history_clean(golden, sample)
    assert _history_issues(golden, sample) == []
    # 对照：在 CRLF 合法样本上再修改已冻结的历史 SQL 内容，必须立即拒绝。
    # 明确按版本 94 定位，不用负下标：若日后已有真实合法尾追加，负下标会移到未冻结尾部。
    bad = copy.deepcopy(sample)
    frozen_94 = next(item for item in bad if item[0] == 94)
    frozen_94[1][-1] = frozen_94[1][-1] + " "
    bad_issues = _history_issues(golden, bad)
    assert any("SQL 内容变化：版本 94" in issue for issue in bad_issues), bad_issues


# ---------------------------------------------------------------------------
# 受审阅的冻结基准更新流程（仅文档与人工步骤；普通测试绝不执行）
#  1. 由维护者在明确指定的不可变 Git 提交上导出最终 ``MIGRATIONS`` 的逐条信息：
#     原始版本号、原始位置、SQL 数量、按序排列的每条 SQL 的 SHA-256、内容摘要；