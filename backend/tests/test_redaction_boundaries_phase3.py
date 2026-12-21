"""A2 输出脱敏边界（阶段三）：日志结构化参数、preview 回退、错误 JSON、Trace 与流式尾部。

所有模拟敏感值都在测试运行时用 uuid 现场拼出，形状不像真实密钥（只能靠登记表
精确匹配；少量故意写成假令牌形状的也用 sk-phase3<hex>）。断言消息只写字段名和
布尔事实，绝不回显模拟值原文。仅使用临时内存 / 本地 SQLite 夹具，不读取真实配置、
凭据或日志，也不联网。
"""

from __future__ import annotations

import io
import json
import logging
import uuid

import pytest

from agent.trace import redact as redact_module
from agent.trace.redact import (
    REDACTED,
    clear_registered_secrets,
    preview,
    redact_any,
    redact_text,
    register_secret,
    sanitize_error_text,
)


def _synthetic(tag: str) -> str:
    """无密钥形状的模拟敏感值：正则认不出，必须靠登记表或字段名规则。"""
    return tag + "-" + uuid.uuid4().hex


def _fake_token() -> str:
    """假令牌形状（运行时生成，非真实凭据）。"""
    return "sk-" + "phase3" + uuid.uuid4().hex[:16]


@pytest.fixture(autouse=True)
def _clean_known_secrets():
    clear_known = clear_registered_secrets
    clear_known()
    yield
    clear_known()


def _assert_not_exposed(text: object, raw: str, label: str) -> None:
    """只报告字段/场景名；失败信息里不带模拟值。

    用显式 if + raise，不用 assert：pytest 的断言重写会把断言表达式操作数原值
    写进失败解释，即使自己写的 message 不含 raw，也会把模拟值回显出来。
    """
    if raw in str(text):
        raise AssertionError(f"{label} 暴露了原始模拟敏感值")


def _must_register(value: str) -> None:
    """登记模拟敏感值；失败只报事实，不把值写进断言解释（也避免 pytest 重写）"""
    if register_secret(value) is not True:
        raise AssertionError("模拟敏感值登记失败（登记表装置未生效）")


def _assert_not_exposed_prefix(text: object, prefix: str, label: str) -> None:
    """同 _assert_not_exposed，检查未定稿/被截断的模拟值前缀；失败信息只报场景标签。"""
    if prefix in str(text):
        raise AssertionError(f"{label} 暴露了模拟敏感值前缀")


def _logger(name: str, fmt: str = "%(levelname)s %(message)s") -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(fmt))
    logger = logging.getLogger(f"agent.tests.phase3.{name}.{uuid.uuid4().hex}")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger, stream


# ---------- 日志：结构化参数（Mapping 规范为 dict / 嵌套容器）----------


def test_log_dict_argument_with_sensitive_fields_is_redacted_and_shape_kept():
    raw_api = _synthetic("plain")
    raw_nested = _synthetic("nested")
    raw_registered = _synthetic("known")
    raw_list = _fake_token()  # 嵌套 tuple 里的位置值只能靠形状正则，不靠键名
    _must_register(raw_registered)

    logger, _ = _logger("dict.structure")
    payload = {
        "api_key": raw_api,
        "normal": "普通说明-keep-me",
        "count": 3,
        "nested": {"password": raw_nested, "note": "nested-visible"},
        "items": [{"token": raw_registered}, ("cookie", raw_list), "tail-item"],
    }
    record = logger.makeRecord(
        logger.name, logging.INFO, __file__, 1, "payload %s", (payload,), None
    )

    # CPython Logger.makeRecord 的标准行为：单个非空 Mapping 参数会被规范为
    # record.args 本身（dict），不是单元素 tuple。打码后仍应是同形 dict、键集合不变。
    assert isinstance(record.args, dict)
    assert set(record.args) == set(payload)
    # 原对象未被就地改写
    if not (isinstance(payload["nested"], dict) and payload["api_key"] == raw_api):
        raise AssertionError("dict.args 原对象被就地改写")
    cleaned = record.args
    assert cleaned["api_key"] == REDACTED
    assert cleaned["normal"] == "普通说明-keep-me"
    assert cleaned["count"] == 3 and type(cleaned["count"]) is int
    assert cleaned["nested"]["password"] == REDACTED
    assert cleaned["nested"]["note"] == "nested-visible"
    assert isinstance(cleaned["nested"], dict)
    assert isinstance(cleaned["items"], list) and cleaned["items"][2] == "tail-item"
    assert cleaned["items"][0]["token"] == REDACTED
    # 非敏感键名本身没有把整棵子树吞掉
    rendered = logger.handlers[0].formatter.format(record)
    for raw, label in (
        (raw_api, "dict.api_key"),
        (raw_nested, "dict.nested.password"),
        (raw_registered, "dict.items.token"),
        (raw_list, "dict.items.cookie"),
    ):
        _assert_not_exposed(rendered, raw, label)
    assert "普通说明-keep-me" in rendered and "nested-visible" in rendered
    assert "payload " in rendered


def test_named_percent_placeholder_template_is_not_eaten_by_redaction():
    # kv 规则命中 "token: %(value)s" 时会把唯一的命名占位符一起吃掉。若计数只数
    # 位置占位符、把命名占位符算成 0，就会误以为模板没变并替换模板；随后
    # logging 用 mapping 参数格式化「没有任何占位符的模板」报 TypeError，日志整条丢失。
    known = _synthetic("known")
    _must_register(known)
    logger, stream = _logger("named.template", "%(message)s")
    logger.warning("token: %(value)s", {"value": known})
    out = stream.getvalue()
    _assert_not_exposed(out, known, "命名模板 value")
    assert "token: ***redacted***" in out, "命名占位符模板被吃后日志未能正常格式化"
    assert REDACTED in out
    for failure in ("Logging error", "TypeError", "KeyError", "not all arguments converted"):
        assert failure not in out, f"命名模板占位符被改坏：{failure}"


def test_nested_log_arguments_are_redacted_with_structure_and_types_kept():
    raw_api = _synthetic("plain")
    raw_nested = _synthetic("nested")
    logger, _ = _logger("nested.args")
    structured = {
        "api_key": raw_api,
        "auth_token": raw_nested,
        "numeric_secret": 99,
        "nested": {"password": raw_nested, "ok": "nested-visible", "count": 4},
        "rows": [{"token": raw_api, "label": "row-keep"}],
        "trace_id": "trace_phase3_keep",
        "count": 7,
    }
    record = logger.makeRecord(logger.name, logging.INFO, __file__, 1, "payload %s", (structured,), None)
    # 单个非空 Mapping 参数经 CPython Logger.makeRecord 规范为 dict（与上例同）；
    # 检查保留原 keys、嵌套容器与简单类型。
    assert isinstance(record.args, dict)
    assert set(record.args) == set(structured)
    cleaned = record.args
    assert cleaned["api_key"] == REDACTED and cleaned["auth_token"] == REDACTED
    assert cleaned["numeric_secret"] == REDACTED
    assert cleaned["nested"]["password"] == REDACTED
    assert cleaned["nested"]["ok"] == "nested-visible" and cleaned["nested"]["count"] == 4
    assert cleaned["rows"][0]["token"] == REDACTED and cleaned["rows"][0]["label"] == "row-keep"
    assert cleaned["trace_id"] == "trace_phase3_keep" and cleaned["count"] == 7
    # 原值未被就地改写；普通数据未受影响（键名不是敏感字段）
    if structured["api_key"] != raw_api:
        raise AssertionError("嵌套结构化参数原对象被就地改写")
    rendered = logger.handlers[0].format(record)
    _assert_not_exposed(rendered, raw_api, "嵌套参数 api_key/rows.token")
    _assert_not_exposed(rendered, raw_nested, "嵌套参数 password/auth_token")
    assert "nested-visible" in rendered and "row-keep" in rendered
    assert "'trace_id': 'trace_phase3_keep'" in rendered and "'count': 7" in rendered
    assert redact_any({"note": "正常文本", "count": 4}) == {"note": "正常文本", "count": 4}


def test_direct_dict_and_list_strings_are_redacted_without_touching_normal_data():
    known = _synthetic("known")
    _must_register(known)
    data = {
        "api_key": "field-value-1",
        "nested": {"password": "field-value-2", "note": "ok-note", "registered": f"a {known} b"},
        "items": [{"token": "field-value-3"}, "tail-visible"],
    }
    out = redact_any(data)
    assert out["api_key"] == REDACTED and out["nested"]["password"] == REDACTED
    assert out["items"][0]["token"] == REDACTED and out["items"][1] == "tail-visible"
    assert out["nested"]["note"] == "ok-note"
    _assert_not_exposed(out, known, "redact_any 嵌套已登记值")
    assert REDACTED in out["nested"]["registered"]
    # 字符串列表里的已登记值 / 假令牌同样被替换，普通列表项不变
    shaped = _fake_token()
    text_out = redact_text(json.dumps([f"a {known}", shaped, "plain-item"], ensure_ascii=False))
    _assert_not_exposed(text_out, known, "JSON 列表 已登记值")
    _assert_not_exposed(text_out, shaped, "JSON 列表 假令牌")
    assert json.loads(text_out)[2] == "plain-item"
    # 非敏感字符串 / 数值不变
    assert redact_text("plain text path=/api/health count=2") == "plain text path=/api/health count=2"
    assert redact_any({"count": 2, "ratio": 0.5, "ok": True, "none": None}) == {
        "count": 2, "ratio": 0.5, "ok": True, "none": None
    }


# ---------- 序列化失败 / 格式化失败的回退路径 ----------





def test_preview_serialization_failure_falls_back_to_redacted_repr():
    raw_api = _synthetic("plain")
    raw_cookie = _synthetic("nested")
    raw_token = _synthetic("list")
    known = _synthetic("known")
    _must_register(known)

    value = {
        "api_key": raw_api,
        "registered": f"tail {known} end",
        "nested": {"cookie": raw_cookie, "note": "可见说明"},
        "items": [{"token": raw_token}, "普通条目"],
        "unserializable": {1},  # set：json.dumps 必然 TypeError，触发 repr 回退
    }
    out = preview(value, limit=2000)
    for raw, label in (
        (raw_api, "preview 回退 api_key"),
        (raw_cookie, "preview 回退 nested.cookie"),
        (raw_token, "preview 回退 items.token"),
        (known, "preview 回退 已登记值"),
    ):
        _assert_not_exposed(out, raw, label)
    assert REDACTED in out
    # 回退仍是可读诊断，不是整段空字符串
    assert "可见说明" in out and "普通条目" in out
    assert "unserializable" in out and "api_key" in out and "registered" in out

    # 正常可序列化对象仍按 JSON 表示，非敏感内容原样保留
    # 注意：redact_any 对结构化键名 *_key 一律替换，这里用不带敏感后缀的普通键。
    normal = {"note": "正常文本", "count": 3, "enabled": True, "ratio": 1.5}
    assert json.loads(preview(normal, limit=2000)) == normal


def test_log_format_failure_fallback_output_is_redacted_and_keeps_diagnostics(monkeypatch):
    raw_api = _synthetic("plain")
    logger, _ = _logger("format.failure")
    stderr = io.StringIO()
    monkeypatch.setattr(logging, "raiseExceptions", True)
    import contextlib

    with contextlib.redirect_stderr(stderr):
        # 模板要两个占位符、实际只提供一个 mapping：'not all arguments converted'。
        logger.warning(
            "bad placeholder %s %s",
            {"api_key": raw_api, "note": "keep-note", "typed_secret": 3},
            stack_info=True,
        )
    err_text = stderr.getvalue()
    _assert_not_exposed(err_text, raw_api, "格式化失败回退 stderr")
    assert "Logging error" in err_text
    assert "bad placeholder %s %s" in err_text
    assert "keep-note" in err_text and REDACTED in err_text
    # 敏感键下的整数同样替换，不因类型放行
    assert "typed_secret': 3" not in err_text, "结构化敏感字段遗漏脱敏"
    assert "TypeError" in err_text or "not all arguments converted" in err_text


# ---------- 字符串 / JSON / 异常 / 错误截断 ----------


def test_json_string_and_error_redaction_keep_normal_fields_and_diagnostics():
    field_raw = _synthetic("plain")
    nested_raw = _synthetic("nested")
    known = _synthetic("known")
    _must_register(known)

    payload = json.dumps(
        {
            "message": f"provider failed for {known}",
            "api_key": field_raw,
            "nested": {"password": nested_raw, "note": "可见内容", "items": [{"token": known}]},
            "count": 3,
            "has_key": True,
        },
        ensure_ascii=False,
    )
    out = redact_text(payload)
    for raw, label in (
        (field_raw, "JSON 字符串 api_key"),
        (nested_raw, "JSON 字符串 nested.password"),
        (known, "JSON 字符串 已登记值"),
    ):
        _assert_not_exposed(out, raw, label)
    parsed = json.loads(out)
    assert parsed["message"].startswith("provider failed for ") and REDACTED in parsed["message"]
    assert parsed["nested"]["note"] == "可见内容"
    assert parsed["count"] == 3 and parsed["has_key"] is True

    # str(exc) 本身就是一整份 JSON：异常出口同样先按结构脱敏，保留原因与其它字段
    exc = RuntimeError(payload)
    err = sanitize_error_text(str(exc), limit=0)
    for raw, label in ((field_raw, "异常消息 api_key"), (nested_raw, "异常消息 nested.password"), (known, "异常消息 已登记值")):
        _assert_not_exposed(err, raw, label)
    parsed_err = json.loads(err)
    assert parsed_err["message"].startswith("provider failed for ") and REDACTED in parsed_err["message"]
    assert parsed_err["nested"]["note"] == "可见内容"
    assert parsed_err["count"] == 3 and parsed_err["has_key"] is True

    # 散文式异常：已登记值与明显令牌形状即使排在消息末尾，也要先替换再截断
    shaped = _fake_token()
    raw_error = "upstream 401 rejected key=" + known + " " + "填充" * 120 + " token=" + shaped
    err = sanitize_error_text(f"RuntimeError: {raw_error}")
    _assert_not_exposed(err, known, "异常消息 已登记值")
    _assert_not_exposed(err, shaped, "异常消息 假令牌")
    assert err.startswith("RuntimeError: upstream 401 rejected key=")
    assert REDACTED in err
    assert len(err) <= 200
    # 普通文本与非敏感数据原样保留
    ordinary = "普通错误：连接超时，重试 3 次 path=/api/health"
    assert redact_text(ordinary) == ordinary
    assert sanitize_error_text(ordinary) == ordinary


# ---------- 流式跨分段（复用 loop 的发布前脱敏入口） ----------


def test_streamed_snapshots_hold_back_partial_registered_value_across_chunks():
    from agent.core.loop import _redact_published

    value = _synthetic("stream")
    _must_register(value)
    chunks = ["前缀很普通", value[:5], value[5:11], value[11:], "后缀"]
    accumulated = ""
    snapshots: list[str] = []
    for chunk in chunks:
        accumulated += chunk
        snapshots.append(_redact_published(accumulated, holdback=True))
    final = _redact_published(accumulated, holdback=False)

    # 普通开头不受影响；未定稿尾部（value 的前半）不提前发布
    assert snapshots[0] == "前缀很普通"
    _assert_not_exposed_prefix(snapshots[1], value[:5], "流式累计快照[1] 未定稿尾部")
    for index, snapshot in enumerate(snapshots):
        _assert_not_exposed(snapshot, value, f"流式累计快照[{index}] 完整值")
        _assert_not_exposed_prefix(snapshot, value[:5], f"流式累计快照[{index}]")
    _assert_not_exposed(final, value, "流式收尾校准")
    assert final == "前缀很普通" + REDACTED + "后缀"


# ---------- 可控遗漏 / 现有直接构造 LogRecord 边界 ----------


async def test_untreated_controlled_output_is_detected_by_leak_assertion(monkeypatch):
    """故意在内存里注入「bus 忘记脱敏」的变异 → 泄漏检查必须能发现（不改生产源码）。"""
    from agent.api.bus import EventBus
    from agent.api.events import EventType, make_event, sse_format

    raw = _synthetic("plain")
    _must_register(raw)
    payload = {"code": "provider_error", "message": f"provider echoed {raw}", "api_key": raw, "attempt": 2}

    clean_bus = EventBus()
    await clean_bus.publish(make_event(EventType.ERROR, payload))
    protected_wire = sse_format(clean_bus._history[-1])
    _assert_not_exposed(protected_wire, raw, "正常总线事件输出")
    assert REDACTED in protected_wire and "attempt" in protected_wire

    # 变异：把集中脱敏入口替换为恒等函数（只在当前测试进程的 monkeypatch 生效）
    monkeypatch.setattr(redact_module, "redact_any", lambda value, **kwargs: value)
    mutated_bus = EventBus()
    await mutated_bus.publish(make_event(EventType.ERROR, payload))
    leaked_wire = sse_format(mutated_bus._history[-1])
    with pytest.raises(AssertionError) as caught:
        _assert_not_exposed(leaked_wire, raw, "故意遗漏脱敏的事件输出")
    # 失败信息仍有场景标签；且不含模拟原文（helper 显式 raise，不触发 pytest 重写）
    assert "故意遗漏脱敏的事件输出" in str(caught.value)
    _assert_not_exposed(str(caught.value), raw, "泄漏检查的断言消息")


def test_factory_logging_is_protected_while_direct_logrecord_remains_documented_boundary():
    raw = _synthetic("plain")
    _must_register(raw)

    # 已知边界（test_log_redaction_forms 已钉住）：直接构造、绕过工厂的记录不受保护
    direct = logging.LogRecord(
        name="manual",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=f"manual record with {raw}",
        args=None,
        exc_info=None,
    )
    # 直接构造的记录没经过工厂（已知边界）：原文仍在。用显式 raise，失败解释只含
    # 场景标签，不经 pytest 断言重写暴露 raw。
    if raw not in direct.getMessage():
        raise AssertionError("直接构造 LogRecord 的已知边界未保持（预期仍不经过工厂）")

    # 真实 logger.makeRecord（Logger 正常路径 → LogRecordFactory）受保护
    logger, _ = _logger("factory.path")
    record = logger.makeRecord(logger.name, logging.WARNING, __file__, 1, "manual %s", (raw,), None)
    _assert_not_exposed(record.getMessage(), raw, "工厂路径 makeRecord")
    assert REDACTED in record.getMessage() and "manual " in record.getMessage()
    assert redact_module.log_redaction_installed() is True


# ---------- Trace 台账的真实输出入口：finish(error) / 话题字段 ----------


async def test_trace_store_finish_error_and_topics_are_protected_without_losing_facts(db_conn):
    raw = _synthetic("plain")
    shaped = _fake_token()
    _must_register(raw)
    from agent.trace.store import TraceStore

    store = TraceStore(db_conn)
    store.begin("t_phase3_err", initial_topic=f"原始话题 {raw}")
    # 旧调用方式：调用方未处理的异常文本直接传入；形态无密钥形状，正则兜底认不出，
    # 只能靠 TraceStore.finish 自己过集中打码来保护。
    raw_error_text = "RuntimeError: upstream 401 for " + raw + " trailing"
    store.finish(
        "t_phase3_err",
        "failed",
        error=raw_error_text,
        final_preview=f"回答正文 {raw} 与 token={shaped} 保留尾句",
        final_topic=f"最终话题 {raw}",
    )
    row = store.get("t_phase3_err")
    assert row is not None
    _assert_not_exposed(row["error"], raw, "TraceStore.finish error")
    _assert_not_exposed(row["error"], shaped, "TraceStore.finish error 假令牌")
    _assert_not_exposed(row["initial_topic"], raw, "TraceStore.begin initial_topic")
    _assert_not_exposed(row["final_topic"], raw, "TraceStore.finish final_topic")
    _assert_not_exposed(row["final_preview"], raw, "TraceStore.finish final_preview")
    _assert_not_exposed(row["final_preview"], shaped, "TraceStore.finish final_preview 假令牌")
    # 正常诊断上下文保留：异常类型、原因、改写的占位符、主题与尾句
    assert row["error"].startswith("RuntimeError: upstream 401 for ")
    assert row["final_preview"].endswith("保留尾句")
    assert row["initial_topic"].startswith("原始话题 ")
    assert row["final_topic"].startswith("最终话题 ")
    assert "RuntimeError" in row["error"]
    assert REDACTED in row["error"] and REDACTED in row["final_preview"] and REDACTED in row["final_topic"]

    # 正常文本保持原样，None 保持 None（不伪造话题/错误）
    store.begin("t_phase3_plain", initial_topic="普通话题")
    store.set_initial_topic("t_phase3_plain", "仍为普通话题")
    store.finish(
        "t_phase3_plain",
        "done",
        error=None,
        final_topic="普通话题",
        final_preview="普通最终回答，没有敏感内容",
    )
    plain = store.get("t_phase3_plain")
    assert plain["initial_topic"] == "仍为普通话题" and plain["final_topic"] == "普通话题"
    assert plain["error"] is None and plain["final_preview"] == "普通最终回答，没有敏感内容"

    # set_initial_topic 也走同一个边界
    store.begin("t_phase3_topic", initial_topic="普通初始")
    store.set_initial_topic("t_phase3_topic", f"补设话题 {shaped}")
    row_topic = store.get("t_phase3_topic")
    _assert_not_exposed(row_topic["initial_topic"], shaped, "TraceStore.set_initial_topic")


async def test_notify_turn_failure_trace_error_is_protected_end_to_end(tmp_path, monkeypatch):
    """真实失败分支（AppContext._execute_notify_turn 的 except）写入 Trace 的 error 也要脱敏。"""
    from agent.api.bus import EventBus
    from agent.config import Settings
    from agent.core.turn import TurnContext
    from agent.credentials.store import MemoryKeyring
    from agent.services.app import AppContext
    from agent.storage.db import connect
    from agent.storage.migrate import apply_migrations

    raw = _synthetic("plain")
    _must_register(raw)

    conn = connect(tmp_path / "mem.sqlite")
    try:
        apply_migrations(conn)
        app_ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
        app_ctx.credentials._kr = MemoryKeyring()
        app_ctx.topics.nodes.get_or_create_user_root()
        topic_id = app_ctx.topics.nodes.create_topic("原任务话题").id
        turn = TurnContext(
            turn_id="t_phase3_notify_fail",
            message="【子任务执行结果】task_id: phase3_task",
            initial_topic=topic_id,
            current_topic=topic_id,
            notify=True,
        )

        # raw 从第 160 个字符开始：消息比 200 长时，旧的 [:200]/[:180] 会先截断
        # 再交给打码（登记值变成前缀后认不回来）。必须先 sanitize 再截断；
        # 断言只报前缀检查的布尔事实，不把 raw 原文放进失败消息。
        async def _broken_adapter():
            raise RuntimeError("notify upstream 503: " + "填充" * 69 + raw + " context=trace-keep")

        monkeypatch.setattr(app_ctx, "build_adapter", _broken_adapter)
        await app_ctx._execute_notify_turn(turn)

        assert turn.status == "failed"
        trace = app_ctx.trace_store.get(turn.turn_id)
        assert trace is not None
        _assert_not_exposed(trace["error"], raw, "通知轮失败 TraceStore error")
        assert trace["status"] == "failed"
        # Trace error 只存 sanitize 后的 str(exc)（不含类名前缀）；保留关闭原因与上下文
        assert trace["error"].startswith("notify upstream 503: ")
        assert "trace-keep" in trace["error"] and REDACTED in trace["error"]
        _assert_not_exposed_prefix(trace["error"], raw[:12], "Trace error")
        # TURN_END 的 error 带异常类名；[:180] 截掉了 trace-keep 尾注，但保留了类型/原因
        _assert_not_exposed_prefix(turn.error, raw[:12], "TURN_END error")
        _assert_not_exposed(turn.error, raw, "通知轮失败 TURN_END error")
        assert turn.error.startswith("RuntimeError: notify upstream 503: ")
        assert REDACTED in turn.error
        assert len(turn.error) < 260
        # ensure_started 原来就以 initial_topic 填 final_topic；失败收口不伪造改写
        assert trace["initial_topic"] == topic_id and trace["final_topic"] == topic_id
    finally:
        conn.close()
