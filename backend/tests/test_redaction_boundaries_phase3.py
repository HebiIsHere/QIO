"""A2 输出脱敏边界（阶段三）：日志结构化参数、preview 回退、错误 JSON、Trace 与流式尾部。

所有模拟敏感值都在测试运行时用 uuid 现场拼出，形状不像真实密钥（只能靠登记表
精确匹配；少量故意写成假令牌形状的也用 sk-phase3<hex>）。断言消息只写字段名和
布尔事实，绝不回显模拟值原文。仅使用临时内存 / 本地 SQLite 夹具，不读取真实配置、
凭据或日志，也不联网。
"""

from __future__ import annotations

import contextlib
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

# ---------- 阶段三 A 收尾：日志模板绑定、递归安全与结构化正文 ----------


class _RecordingStreamHandler(logging.StreamHandler):
    def __init__(self, stream: io.StringIO) -> None:
        super().__init__(stream)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        super().emit(record)


def _recording_logger(name: str, fmt: str = "%(message)s") -> tuple[logging.Logger, io.StringIO, list[logging.LogRecord]]:
    stream = io.StringIO()
    handler = _RecordingStreamHandler(stream)
    handler.setFormatter(logging.Formatter(fmt))
    logger = logging.getLogger(f"agent.tests.phase3.recording.{name}.{uuid.uuid4().hex}")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger, stream, handler.records


def _assert_preserved_raw(actual: object, raw: str, label: str) -> None:
    if actual != raw:
        raise AssertionError(f"{label} 未保留调用方原值")


def _assert_no_logging_failure(out: str, err: str, label: str) -> None:
    for failure in ("Logging error", "TypeError", "KeyError", "RecursionError", "Traceback", "not all arguments converted"):
        if failure in out or failure in err:
            raise AssertionError(f"{label} 出现日志格式化/脱敏异常类型：{failure}")


@pytest.mark.parametrize("label_kind", ["token", "api_key"])
def test_named_percent_sensitive_label_redacts_unregistered_plain_mapping_value(label_kind):
    raw = _synthetic("plain")
    if redact_module.registered_secret_count() != 0:
        raise AssertionError("本用例要求未登记模拟敏感值")
    template = "token: %(value)s" if label_kind == "token" else "api_key=%(v)s"
    param = "value" if label_kind == "token" else "v"
    mapping = {param: raw}
    logger, stream = _logger("named.unregistered." + label_kind, "%(message)s")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info(template, mapping)
    out, err = stream.getvalue(), stderr.getvalue()
    _assert_not_exposed(out, raw, f"{label_kind} 未登记命名参数最终输出")
    _assert_not_exposed(err, raw, f"{label_kind} 未登记命名参数错误输出")
    assert REDACTED in out, f"{label_kind} 未登记命名参数没有替换为固定占位"
    if template.split("%(")[0] not in out:
        raise AssertionError(f"{label_kind} 模板的明确敏感字段标记丢失")
    assert "Logging error" not in err
    if mapping != {param: raw}:
        raise AssertionError("命名参数 mapping 原输入被改写")


def test_named_percent_sensitive_labels_redact_registered_and_keep_mixed_typed_fields():
    registered = _synthetic("known")
    unregistered = _synthetic("plain")
    _must_register(registered)
    template = (
        "token: %(value)s / api_key=%(v)s / user=%(user)s / attempts=%(attempts)d "
        "/ ratio=%(ratio).2f / enabled=%(enabled)s / suffix=%(suffix)s"
    )
    payload = {
        "value": registered,
        "v": unregistered,
        "user": "alice-visible",
        "attempts": 7,
        "ratio": 1.25,
        "enabled": True,
        "suffix": "tail-visible",
    }
    logger, stream, records = _recording_logger("named.mixed")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info(template, payload)
    out, err = stream.getvalue(), stderr.getvalue()
    _assert_not_exposed(out, registered, "混合命名参数 已登记值")
    _assert_not_exposed(out, unregistered, "混合命名参数 未登记值")
    _assert_not_exposed(err, registered, "混合命名参数错误输出 已登记值")
    _assert_not_exposed(err, unregistered, "混合命名参数错误输出 未登记值")
    _assert_no_logging_failure(out, err, "混合命名参数格式")
    for expected in (
        "token: ***redacted***",
        "api_key=***redacted***",
        "user=alice-visible",
        "attempts=7",
        "ratio=1.25",
        "enabled=True",
        "suffix=tail-visible",
        REDACTED,
    ):
        if expected not in out:
            raise AssertionError(f"混合命名参数丢失普通内容或格式：{expected if expected == REDACTED else expected.split(chr(61))[0].split(chr(58))[0]}")
    if len(records) != 1 or not isinstance(records[0].args, dict):
        raise AssertionError("命名模板的 mapping 参数结构未保持为 dict")
    args = records[0].args
    if set(args) != set(payload):
        raise AssertionError("命名模板的参数键集合/数量被改动")
    expected_types = {
        "value": str, "v": str, "user": str, "attempts": int,
        "ratio": float, "enabled": bool, "suffix": str,
    }
    for key, expected_type in expected_types.items():
        if type(args[key]) is not expected_type:
            raise AssertionError(f"命名模板参数类型被改动：字段 {key}")
    if args["attempts"] != 7 or args["ratio"] != 1.25 or args["enabled"] is not True:
        raise AssertionError("命名模板的普通数值/布尔参数被改动")
    _assert_preserved_raw(payload["value"], registered, "混合命名参数输入 value")
    _assert_preserved_raw(payload["v"], unregistered, "混合命名参数输入 v")
    assert payload["user"] == "alice-visible" and payload["attempts"] == 7
    assert type(payload["ratio"]) is float and payload["ratio"] == 1.25 and payload["enabled"] is True


def test_named_and_positional_percent_placeholders_format_normally_without_sensitive_labels():
    logger, stream, records = _recording_logger("percent.normal")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info("greeting %(person)s count=%(count)d ratio=%(ratio).2f", {"person": "alice", "count": 4, "ratio": 1.5})
        logger.info("worker %s processed %d items in %.2fs", "alpha", 3, 0.5)
        logger.info("ordinary value=%(value)s v=%(v)s count=%(count)d", {"value": "ordinary-value-visible", "v": "ordinary-v-visible", "count": 5})
    out, err = stream.getvalue(), stderr.getvalue()
    _assert_no_logging_failure(out, err, "普通命名/位置占位符格式")
    if err:
        raise AssertionError("普通占位符格式化写了错误输出")
    for expected in (
        "greeting alice count=4 ratio=1.50",
        "worker alpha processed 3 items in 0.50s",
        "ordinary value=ordinary-value-visible v=ordinary-v-visible count=5",
    ):
        if expected not in out:
            raise AssertionError(f"普通占位符格式化结果不完整：{expected[:14]}")
    if REDACTED in out:
        raise AssertionError("不含敏感字段标记的普通占位符被误脱敏")
    if len(records) != 3:
        raise AssertionError("普通占位符日志条数不完整")
    for record in records:
        if not isinstance(record.args, (dict, tuple)):
            raise AssertionError("普通占位符参数容器类型被改动")
    if records[1].args != ("alpha", 3, 0.5) or [type(v) for v in records[1].args] != [str, int, float]:
        raise AssertionError("普通位置参数数量或类型被改动")
    if records[2].args.get("count") != 5 or type(records[2].args.get("count")) is not int:
        raise AssertionError("普通命名参数类型被改动")
    assert records[0].args["person"] == "alice" and records[2].args["value"] == "ordinary-value-visible" and records[2].args["v"] == "ordinary-v-visible"


def test_log_redaction_terminates_on_container_cycles_and_redacts_sensitive_siblings():
    raw_dict = _synthetic("plain")
    raw_list = _synthetic("nested")
    raw_mutual = _synthetic("mutual")
    cyclic_dict = {"api_key": raw_dict, "note": "dict-visible-marker"}
    cyclic_dict["self"] = cyclic_dict
    cyclic_list = [{"password": raw_list, "note": "list-visible-marker"}]
    cyclic_list.append(cyclic_list)
    mutual_dict = {"token": raw_mutual, "title": "mutual-visible-marker"}
    mutual_list = [mutual_dict, "mutual-tail-visible-marker"]
    mutual_dict["items"] = mutual_list
    cases = [
        ("dict-self", cyclic_dict, (raw_dict,), "dict-visible-marker"),
        ("list-self", cyclic_list, (raw_list,), "list-visible-marker"),
        ("dict-list-mutual", mutual_dict, (raw_mutual,), "mutual-visible-marker"),
    ]
    for label, payload, raws, visible in cases:
        logger, stream = _logger("cycles." + label, "%(message)s")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            logger.warning("as_s=%s as_r=%r", payload, payload)
        out, err = stream.getvalue(), stderr.getvalue()
        for raw in raws:
            _assert_not_exposed(out, raw, f"{label} 最终输出")
            _assert_not_exposed(err, raw, f"{label} 错误输出")
        _assert_no_logging_failure(out, err, label)
        assert REDACTED in out, f"{label} 循环位置没有固定安全占位"
        assert visible in out, f"{label} 普通相邻内容丢失"
    if cyclic_dict["self"] is not cyclic_dict:
        raise AssertionError("dict 自引用输入被改动")
    _assert_preserved_raw(cyclic_dict["api_key"], raw_dict, "dict 自引用输入 api_key")
    if cyclic_list[-1] is not cyclic_list:
        raise AssertionError("list 自引用输入被改动")
    _assert_preserved_raw(cyclic_list[0]["password"], raw_list, "list 自引用输入 password")
    if mutual_dict["items"] is not mutual_list or mutual_list[0] is not mutual_dict:
        raise AssertionError("dict/list 相互引用输入被改动")
    _assert_preserved_raw(mutual_dict["token"], raw_mutual, "相互引用输入 token")
    assert cyclic_dict["note"] == "dict-visible-marker" and cyclic_list[0]["note"] == "list-visible-marker" and mutual_dict["title"] == "mutual-visible-marker"


def test_log_redaction_caps_excessive_nesting_with_fixed_placeholder_and_keeps_shallow_content():
    raw_deep = _synthetic("deep")
    nested = {"note": raw_deep}
    for _ in range(120):
        nested = {"layer": nested}
    logger, stream = _logger("depth.args", "%(message)s")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.warning("deep_s=%s deep_r=%r", nested, nested)
    out, err = stream.getvalue(), stderr.getvalue()
    _assert_not_exposed(out, raw_deep, "超安全深度最终输出")
    _assert_not_exposed(err, raw_deep, "超安全深度错误输出")
    _assert_no_logging_failure(out, err, "超安全深度")
    assert REDACTED in out, "超安全深度没有固定安全占位"
    shallow_logger, shallow_stream = _logger("depth.shallow", "%(message)s")
    shallow_stderr = io.StringIO()
    shallow = {"note": "shallow-visible", "count": 2, "rows": [1, "shallow-row", 2.5]}
    with contextlib.redirect_stderr(shallow_stderr):
        shallow_logger.warning("shallow=%s", shallow)
    shallow_out, shallow_err = shallow_stream.getvalue(), shallow_stderr.getvalue()
    _assert_no_logging_failure(shallow_out, shallow_err, "浅层普通嵌套")
    for expected in ("'note': 'shallow-visible'", "'count': 2", "'shallow-row'", "2.5"):
        if expected not in shallow_out:
            raise AssertionError("浅层普通嵌套内容或类型展示丢失")
    if REDACTED in shallow_out or shallow_err:
        raise AssertionError("浅层普通嵌套被误脱敏")
    if type(shallow["rows"]) is not list or type(shallow["count"]) is not int:
        raise AssertionError("浅层普通嵌套输入类型被改动")


def test_log_redaction_allows_shared_normal_subobjects_and_preserves_container_types():
    raw_shared = _synthetic("nested")
    shared = {
        "note": "shared-visible-marker",
        "password": raw_shared,
        "rows": [1, "list-item-visible", 2.5, True, None],
        "coords": ("tuple-item-visible", 2, 1.5, False),
    }
    payload = {"left": shared, "right": shared, "ordinary": "top-visible-marker"}
    cleaned = redact_module._redact_arg_leaf(payload)
    if type(cleaned) is not dict or set(cleaned) != {"left", "right", "ordinary"}:
        raise AssertionError("共享子对象外层参数结构被改动")
    for side in ("left", "right"):
        child = cleaned[side]
        if type(child) is not dict or set(child) != set(shared):
            raise AssertionError(f"共享子对象未保留 dict 形状：{side}")
        if child["note"] != "shared-visible-marker" or child["password"] != REDACTED:
            raise AssertionError(f"共享子对象敏感字段脱敏/普通字段保留失败：{side}")
        rows = child["rows"]
        if type(rows) is not list or len(rows) != 5:
            raise AssertionError(f"共享子对象列表类型或长度被改动：{side}")
        if [type(value) for value in rows] != [int, str, float, bool, type(None)]:
            raise AssertionError(f"共享子对象列表内普通类型被改动：{side}")
        if rows[0] != 1 or rows[1] != "list-item-visible" or rows[2] != 2.5 or rows[3] is not True or rows[4] is not None:
            raise AssertionError(f"共享子对象列表普通内容被改动：{side}")
        coords = child["coords"]
        if type(coords) is not tuple or len(coords) != 4:
            raise AssertionError(f"共享子对象 tuple 类型或长度被改动：{side}")
        if coords[0] != "tuple-item-visible" or coords[1] != 2 or coords[2] != 1.5 or coords[3] is not False:
            raise AssertionError(f"共享子对象 tuple 内容或类型被改动：{side}")
    _assert_preserved_raw(shared["password"], raw_shared, "共享子对象原输入 password")
    if type(payload["rows"] if "rows" in payload else shared["rows"]) is not list or shared["note"] != "shared-visible-marker":
        raise AssertionError("共享子对象原输入被就地改写")
    logger, stream = _logger("shared.objects", "%(message)s")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info("left=%s right=%r", payload, payload)
    out, err = stream.getvalue(), stderr.getvalue()
    _assert_not_exposed(out, raw_shared, "共享子对象最终输出")
    _assert_not_exposed(err, raw_shared, "共享子对象错误输出")
    _assert_no_logging_failure(out, err, "共享子对象")
    if out != "left=" + str(cleaned) + " right=" + repr(cleaned) + "\n":
        raise AssertionError("共享同一正常子对象的两个字段最终格式化结果被改变")
    assert "top-visible-marker" in out and "shared-visible-marker" in out and "tuple-item-visible" in out and REDACTED in out


def test_structured_message_dict_list_tuple_redact_fields_registered_and_inline_values():
    known = _synthetic("known")
    raw_dict = _synthetic("plain")
    raw_nested = _synthetic("nested")
    raw_list = _synthetic("list")
    raw_tuple = _synthetic("tuple")
    shaped = _fake_token()
    _must_register(known)
    dict_body = {
        "api_key": raw_dict,
        "note": "dict-body-visible",
        "registered_note": f"registered-only {known}",
        "nested": {"password": raw_nested, "label": "nested-body-visible", "count": 4},
        "rows": [{"token": shaped, "label": "shape-body-visible"}],
        "count": 7,
        "ratio": 1.5,
        "enabled": True,
    }
    list_body = [
        {"password": raw_list, "label": "list-body-visible"},
        {"token": known, "label": "registered-body-visible"},
        f"prefix {known} suffix",
        shaped,
        "plain-tail-visible",
    ]
    tuple_body = ({"secret": raw_tuple, "label": "tuple-body-visible"}, "tuple-tail-visible")
    logger, stream = _logger("structured.direct", "%(message)s")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info(dict_body)
        logger.info(list_body)
        logger.info(tuple_body)
    out, err = stream.getvalue(), stderr.getvalue()
    for raw, label in (
        (raw_dict, "字典正文 api_key"),
        (raw_nested, "字典正文 nested.password"),
        (raw_list, "列表正文 password"),
        (raw_tuple, "元组正文 secret"),
        (known, "结构化正文 已登记值"),
        (shaped, "结构化正文 形状兜底/敏感字段"),
    ):
        _assert_not_exposed(out, raw, label)
        _assert_not_exposed(err, raw, label + " 错误输出")
    _assert_no_logging_failure(out, err, "结构化正文")
    for visible in (
        "dict-body-visible", "nested-body-visible", "shape-body-visible",
        "list-body-visible", "registered-body-visible", "plain-tail-visible",
        "tuple-body-visible", "tuple-tail-visible",
        "'count': 7", "'ratio': 1.5", "'enabled': True", "'count': 4",
    ):
        if visible not in out:
            raise AssertionError(f"结构化正文普通内容或类型展示丢失：{visible}")
    assert REDACTED in out, "结构化正文没有固定安全占位"
    _assert_preserved_raw(dict_body["api_key"], raw_dict, "结构化字典原输入 api_key")
    _assert_preserved_raw(dict_body["nested"]["password"], raw_nested, "结构化字典原输入 nested.password")
    _assert_preserved_raw(dict_body["rows"][0]["token"], shaped, "结构化字典原输入 rows.token")
    if not dict_body["registered_note"].startswith("registered-only ") or dict_body["count"] != 7 or type(dict_body["ratio"]) is not float or dict_body["enabled"] is not True:
        raise AssertionError("结构化字典原输入普通内容/类型被改写")
    _assert_preserved_raw(list_body[0]["password"], raw_list, "结构化列表原输入 password")
    _assert_preserved_raw(list_body[1]["token"], known, "结构化列表原输入 已登记值")
    if list_body[2] != f"prefix {known} suffix" or list_body[3] != shaped or list_body[4] != "plain-tail-visible":
        raise AssertionError("结构化列表原输入普通内容或已登记值被改写")
    if type(tuple_body) is not tuple or len(tuple_body) != 2:
        raise AssertionError("结构化元组原输入形状被改写")
    _assert_preserved_raw(tuple_body[0]["secret"], raw_tuple, "结构化元组原输入 secret")
    assert tuple_body[1] == "tuple-tail-visible"


def test_plain_structured_messages_format_normally_and_keep_container_types():
    normal_dict = {
        "note": "normal-dict-visible", "count": 3, "ratio": 1.5, "enabled": True,
        "nothing": None, "rows": [1, "row-visible", 2.5], "slot": ("nested-tuple-visible", 2),
    }
    normal_list = [{"note": "normal-list-visible"}, ("tuple-visible", 2)]
    logger, stream, records = _recording_logger("structured.normal")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info(normal_dict)
        logger.info(normal_list)
    out, err = stream.getvalue(), stderr.getvalue()
    _assert_no_logging_failure(out, err, "普通结构化正文")
    if err:
        raise AssertionError("普通结构化正文写了错误输出")
    if out != str(normal_dict) + "\n" + str(normal_list) + "\n":
        raise AssertionError("普通结构化正文最终格式化结果被改变")
    if REDACTED in out:
        raise AssertionError("普通结构化正文被误脱敏")
    if len(records) != 2 or type(records[0].msg) is not dict or type(records[1].msg) is not list:
        raise AssertionError("普通结构化正文的顶层容器类型未保持")
    cleaned_dict, cleaned_list = records[0].msg, records[1].msg
    if set(cleaned_dict) != set(normal_dict):
        raise AssertionError("普通结构化正文 dict 键/长度被改变")
    if [type(cleaned_dict[key]) for key in ("note", "count", "ratio", "enabled", "nothing", "rows", "slot")] != [str, int, float, bool, type(None), list, tuple]:
        raise AssertionError("普通结构化正文 dict 内简单类型/容器类型未保持")
    if [type(value) for value in cleaned_dict["rows"]] != [int, str, float]:
        raise AssertionError("普通结构化正文 list 内数值/字符串类型未保持")
    if [type(value) for value in cleaned_dict["slot"]] != [str, int]:
        raise AssertionError("普通结构化正文嵌套 tuple 内类型未保持")
    if type(cleaned_list) is not list or type(cleaned_list[1]) is not tuple or len(cleaned_list) != 2:
        raise AssertionError("普通结构化正文 list/tuple 形状未保持")


def test_structured_message_bodies_with_cycles_and_deep_nesting_are_redacted_safely():
    raw_dict = _synthetic("plain")
    raw_list = _synthetic("nested")
    raw_mutual = _synthetic("mutual")
    raw_deep = _synthetic("deep")
    cyclic_dict = {"api_key": raw_dict, "note": "body-dict-visible"}
    cyclic_dict["self"] = cyclic_dict
    cyclic_list = [{"password": raw_list, "note": "body-list-visible"}]
    cyclic_list.append(cyclic_list)
    mutual_dict = {"token": raw_mutual, "note": "body-mutual-visible"}
    mutual_list = [mutual_dict, "body-mutual-tail-visible"]
    mutual_dict["items"] = mutual_list
    deep = {"note": raw_deep}
    for _ in range(120):
        deep = {"layer": deep}
    cases = [
        ("dict-self", cyclic_dict, (raw_dict,), "body-dict-visible"),
        ("list-self", cyclic_list, (raw_list,), "body-list-visible"),
        ("dict-list-mutual", mutual_dict, (raw_mutual,), "body-mutual-visible"),
        ("deep-nesting", deep, (raw_deep,), None),
    ]
    for label, payload, raws, visible in cases:
        logger, stream = _logger("structured.edge." + label, "%(message)s")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            logger.info(payload)
        out, err = stream.getvalue(), stderr.getvalue()
        for raw in raws:
            _assert_not_exposed(out, raw, f"结构化正文 {label} 最终输出")
            _assert_not_exposed(err, raw, f"结构化正文 {label} 错误输出")
        _assert_no_logging_failure(out, err, f"结构化正文 {label}")
        assert REDACTED in out, f"结构化正文 {label} 没有固定安全占位"
        if visible is not None:
            assert visible in out, f"结构化正文 {label} 普通相邻内容丢失"
    if cyclic_dict["self"] is not cyclic_dict:
        raise AssertionError("结构化 dict 正文原输入被改动")
    _assert_preserved_raw(cyclic_dict["api_key"], raw_dict, "结构化 dict 正文原输入 api_key")
    if cyclic_list[-1] is not cyclic_list:
        raise AssertionError("结构化 list 正文原输入被改动")
    _assert_preserved_raw(cyclic_list[0]["password"], raw_list, "结构化 list 正文原输入 password")
    if mutual_dict["items"] is not mutual_list or mutual_list[0] is not mutual_dict:
        raise AssertionError("结构化相互引用正文原输入被改动")
    _assert_preserved_raw(mutual_dict["token"], raw_mutual, "结构化相互引用正文原输入 token")
    assert cyclic_dict["note"] == "body-dict-visible" and cyclic_list[0]["note"] == "body-list-visible" and mutual_dict["note"] == "body-mutual-visible"
    deepest = deep
    for _ in range(120):
        deepest = deepest["layer"]
    _assert_preserved_raw(deepest["note"], raw_deep, "结构化深嵌套正文原输入")

# ---------- 阶段三 A 验收回归：引号敏感绑定 / 数值格式 / 模板绑定层级 ----------


@pytest.mark.parametrize("form", ["double", "single", "spaced", "json", "python_dict"])
def test_quoted_named_percent_sensitive_bindings_redact_and_keep_neighbors(form):
    raw = _synthetic("plain")
    if redact_module.registered_secret_count() != 0:
        raise AssertionError("本用例要求未登记模拟敏感值")
    cases = {
        "double": ('token="%(v)s" user="%(user)s" attempts=%(attempts)d', 'token="***redacted***" user="alice-visible" attempts=7'),
        "single": ("token='%(v)s' user='%(user)s' attempts=%(attempts)d", "token='***redacted***' user='alice-visible' attempts=7"),
        "spaced": ('api_key = "%(v)s" note = \'%(note)s\' attempts = %(attempts)d', 'api_key = "***redacted***" note = \'ordinary-note\' attempts = 7'),
        "json": ('{"api_key":"%(v)s","note":"%(note)s","attempts":%(attempts)d}', '{"api_key":"***redacted***","note":"ordinary-note","attempts":7}'),
        "python_dict": ("{'password': '%(v)s', 'note': '%(note)s', 'attempts': %(attempts)d}", "{'password': '***redacted***', 'note': 'ordinary-note', 'attempts': 7}"),
    }
    template, expected = cases[form]
    mapping = {"v": raw, "user": "alice-visible", "note": "ordinary-note", "attempts": 7}
    original = dict(mapping)
    logger, stream, records = _recording_logger("named.quoted." + form)
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info(template, mapping)
    out, err = stream.getvalue(), stderr.getvalue()
    _assert_not_exposed(out, raw, f"{form} 未登记命名参数最终输出")
    _assert_not_exposed(err, raw, f"{form} 未登记命名参数错误输出")
    _assert_no_logging_failure(out, err, f"{form} 引号敏感命名模板")
    if out != expected + "\n" or err:
        raise AssertionError(f"{form} 引号敏感命名模板格式或相邻普通字段被改变")
    if len(records) != 1 or type(records[0].args) is not dict or set(records[0].args) != set(original):
        raise AssertionError(f"{form} 命名模板参数容器形状/键集合被改动")
    args = records[0].args
    if args["v"] != REDACTED or type(args["v"]) is not str:
        raise AssertionError(f"{form} 绑定参数没有替换为字符串固定占位")
    for key, value in original.items():
        if key != "v" and (args[key] != value or type(args[key]) is not type(value)):
            raise AssertionError(f"{form} 相邻非敏感命名参数值或类型被改动：{key}")
    if mapping != original:
        raise AssertionError(f"{form} 命名参数 mapping 原输入被改写")


def test_quoted_sensitive_binding_redacts_unregistered_value_in_format_failure_output(monkeypatch):
    raw = _synthetic("plain")
    logger, _, _ = _recording_logger("named.quoted.failure")
    stderr = io.StringIO()
    monkeypatch.setattr(logging, "raiseExceptions", True)
    with contextlib.redirect_stderr(stderr):
        # 模板故意缺少一个占位符参数触发 logging 错误诊断；Arguments 不能带出敏感原文。
        logger.warning('token="%(v)s" missing=%(missing)s', {"v": raw, "keep": "failure-keep-note"})
    err = stderr.getvalue()
    _assert_not_exposed(err, raw, "引号模板格式化失败诊断 stderr")
    if "Logging error" not in err or "failure-keep-note" not in err or REDACTED not in err:
        raise AssertionError("引号模板错误诊断丢失了场景信息或固定占位")


def test_numeric_named_percent_placeholders_bound_to_sensitive_values_redact_without_losing_diagnostics():
    raw = _synthetic("plain")
    raw_int = 700000 + uuid.uuid4().int % 100000
    raw_float = 10.0 + (uuid.uuid4().int % 90000) / 1000.0
    raw_float_text = f"{raw_float:.2f}"
    if redact_module.registered_secret_count() != 0:
        raise AssertionError("本用例要求未登记模拟敏感值")
    template = (
        "token=%(v)s secret_count=%(v_int)d padded_secret=%(v_padded)05d "
        "password_ratio=%(v_fee).2f count=%(count)d ratio=%(ratio).2f note=%(note)s"
    )
    payload = {"v": raw, "v_int": raw_int, "v_padded": raw_int, "v_fee": raw_float, "count": 7, "ratio": 1.5, "note": "typed-tail-visible"}
    original = dict(payload)
    logger, stream, records = _recording_logger("named.numeric")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info(template, payload)
    out, err = stream.getvalue(), stderr.getvalue()
    for raw_value, label in ((raw, "字符串"), (str(raw_int), "整数"), (raw_float_text, "浮点")):
        _assert_not_exposed(out, raw_value, f"数值敏感命名格式 {label}值最终输出")
        _assert_not_exposed(err, raw_value, f"数值敏感命名格式 {label}值错误输出")
    _assert_no_logging_failure(out, err, "数值敏感命名格式")
    expected = "token=***redacted*** secret_count=***redacted*** padded_secret=***redacted*** password_ratio=***redacted*** count=7 ratio=1.50 note=typed-tail-visible"
    if out != expected + "\n" or err:
        raise AssertionError("数值敏感命名占位符脱敏后的日志格式、普通数值语义或相邻字段被改变")
    if len(records) != 1 or type(records[0].args) is not dict or set(records[0].args) != set(original):
        raise AssertionError("数值敏感命名模板参数容器形状/键集合被改动")
    args = records[0].args
    for key in ("v", "v_int", "v_padded", "v_fee"):
        if args[key] != REDACTED or type(args[key]) is not str:
            raise AssertionError(f"数值敏感命名参数未替换为字符串固定占位：{key}")
    for key, expected_type in {"count": int, "ratio": float, "note": str}.items():
        if args[key] != original[key] or type(args[key]) is not expected_type:
            raise AssertionError(f"非敏感命名参数值或类型被改动：{key}")
    if payload != original or type(payload["v_int"]) is not int or type(payload["v_fee"]) is not float:
        raise AssertionError("命名参数 mapping 原输入值或数值类型被改写")


def test_escaped_percent_literals_stay_literal_while_real_sensitive_placeholder_is_encoded_safely():
    raw = _synthetic("plain")
    raw_float = 10.0 + (uuid.uuid4().int % 90000) / 1000.0
    template = "token=%(v)s literal=100%% done escaped=%%(v_fee)d password_ratio=%%%(v_fee).2f"
    mapping = {"v": raw, "v_fee": raw_float}
    original = dict(mapping)
    logger, stream, records = _recording_logger("named.escaped_percent")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info(template, mapping)
    out, err = stream.getvalue(), stderr.getvalue()
    for raw_value, label in ((raw, "普通字符串"), (f"{raw_float:.2f}", "浮点")):
        _assert_not_exposed(out, raw_value, f"转义百分号模板 {label}最终输出")
        _assert_not_exposed(err, raw_value, f"转义百分号模板 {label}错误输出")
    _assert_no_logging_failure(out, err, "转义百分号模板")
    expected = "token=***redacted*** literal=100% done escaped=%(v_fee)d password_ratio=%***redacted***"
    if out != expected + "\n" or err:
        raise AssertionError("转义百分号字面未被保留，或真正敏感数值占位符未安全格式化")
    if len(records) != 1 or type(records[0].args) is not dict or mapping != original:
        raise AssertionError("转义百分号模板的参数形状或 mapping 原输入被改写")
    args = records[0].args
    for key in ("v", "v_fee"):
        if args[key] != REDACTED or type(args[key]) is not str:
            raise AssertionError(f"转义百分号模板的敏感命名参数未替换为字符串固定占位：{key}")


def test_template_secret_params_bind_only_direct_mapping_and_keep_nested_protections():
    raw_top = _synthetic("plain")
    raw_password = _synthetic("nested")
    raw_token = _synthetic("token")
    raw_api_key = _synthetic("api")
    registered = _synthetic("known")
    shaped = _fake_token()
    raw_cycle = _synthetic("cycle")
    raw_deep = _synthetic("deep")
    _must_register(registered)
    shared = {"v": "shared-v-visible", "note": "shared-note-visible"}
    meta = {
        "v": "ordinary-text", "password": raw_password, "token": raw_token, "api_key": raw_api_key,
        "registered_note": f"prefix {registered} suffix", "shaped_note": shaped,
        "left": shared, "right": shared, "items": [{"v": "list-v-visible", "token": raw_token}],
        "pair": ({"v": "tuple-v-visible", "api_key": raw_api_key}, "tuple-tail-visible"),
    }
    cyclic = {"v": "cycle-v-visible", "password": raw_cycle, "note": "cycle-note-visible"}
    cyclic["self"] = cyclic
    deep = {"v": "deep-v-visible", "password": raw_deep}
    for _ in range(120):
        deep = {"layer": deep}
    payload = {"v": raw_top, "meta": meta, "cyclic": cyclic, "deep": deep}
    logger, stream, records = _recording_logger("named.scope")
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        logger.info("token=%(v)s payload=%(meta)s cyclic=%(cyclic)s deep=%(deep)s", payload)
    out, err = stream.getvalue(), stderr.getvalue()
    for raw_value, label in ((raw_top, "顶层 v"), (registered, "嵌套已登记值"), (shaped, "嵌套内容规则假令牌"), (raw_cycle, "循环敏感字段"), (raw_deep, "超深嵌套敏感字段")):
        _assert_not_exposed(out, raw_value, f"模板绑定作用域 {label}最终输出")
        _assert_not_exposed(err, raw_value, f"模板绑定作用域 {label}错误输出")
    _assert_no_logging_failure(out, err, "模板绑定作用域")
    if len(records) != 1 or type(records[0].args) is not dict or err:
        raise AssertionError("模板绑定作用域参数容器形状被改动或写了错误输出")
    cleaned = records[0].args
    if cleaned["v"] != REDACTED or type(cleaned["v"]) is not str:
        raise AssertionError("模板绑定作用域顶层 v 未替换为字符串固定占位")
    cleaned_meta = cleaned["meta"]
    if type(cleaned_meta) is not dict or set(cleaned_meta) != set(meta) or cleaned_meta["v"] != "ordinary-text":
        raise AssertionError("模板产生的敏感参数名被误用到嵌套普通字段 meta.v 或改变了形状")
    for key in ("password", "token", "api_key"):
        if cleaned_meta[key] != REDACTED:
            raise AssertionError(f"嵌套自身敏感字段未遮盖：{key}")
    registered_note = cleaned_meta["registered_note"]
    if REDACTED not in registered_note or not registered_note.startswith("prefix ") or not registered_note.endswith(" suffix"):
        raise AssertionError("嵌套普通字段的已登记值遮盖或保留诊断文本失败")
    if REDACTED not in cleaned_meta["shaped_note"] or shaped in cleaned_meta["shaped_note"]:
        raise AssertionError("嵌套普通字段的密钥形状内容规则失效")
    for side in ("left", "right"):
        if cleaned_meta[side] != {"v": "shared-v-visible", "note": "shared-note-visible"}:
            raise AssertionError(f"共享普通子对象在不同位置的内容不一致或被误遮盖：{side}")
    if type(cleaned_meta["items"]) is not list or cleaned_meta["items"][0] != {"v": "list-v-visible", "token": REDACTED}:
        raise AssertionError("模板绑定作用域在嵌套 list 中误遮盖普通 v、丢失形状或未遮盖自身 token")
    if type(cleaned_meta["pair"]) is not tuple or cleaned_meta["pair"] != ({"v": "tuple-v-visible", "api_key": REDACTED}, "tuple-tail-visible"):
        raise AssertionError("模板绑定作用域在嵌套 tuple 中误遮盖普通 v、丢失形状/相邻项或未遮盖自身 api_key")
    cleaned_cycle = cleaned["cyclic"]
    if type(cleaned_cycle) is not dict or cleaned_cycle.get("v") != "cycle-v-visible" or cleaned_cycle.get("password") != REDACTED or cleaned_cycle.get("note") != "cycle-note-visible" or cleaned_cycle.get("self") != REDACTED:
        raise AssertionError("模板绑定作用域循环嵌套的普通/敏感字段或回边安全占位处理丢失")
    if REDACTED not in str(cleaned["deep"]):
        raise AssertionError("模板绑定作用域超深嵌套没有固定安全占位")
    for visible in ("token=***redacted***", "ordinary-text", "cycle-v-visible", "shared-v-visible", "list-v-visible", "tuple-v-visible", "tuple-tail-visible"):
        if visible not in out:
            raise AssertionError(f"模板绑定作用域普通诊断内容或固定占位未进入最终日志：{visible}")
    if payload["v"] != raw_top or meta["v"] != "ordinary-text" or shared != {"v": "shared-v-visible", "note": "shared-note-visible"}:
        raise AssertionError("模板绑定作用域原输入普通值被改写")
    for container, key, raw_value in ((meta, "password", raw_password), (meta, "token", raw_token), (meta, "api_key", raw_api_key), (meta, "shaped_note", shaped), (meta["items"][0], "token", raw_token), (meta["pair"][0], "api_key", raw_api_key), (cyclic, "password", raw_cycle)):
        _assert_preserved_raw(container[key], raw_value, f"模板绑定作用域原输入 {key}")
    if meta["registered_note"] != f"prefix {registered} suffix" or meta["left"] is not shared or meta["right"] is not shared or meta["items"][0]["v"] != "list-v-visible" or meta["pair"][0]["v"] != "tuple-v-visible" or meta["pair"][1] != "tuple-tail-visible":
        raise AssertionError("模板绑定作用域原输入相邻普通内容或共享引用被改写")
    if cyclic["self"] is not cyclic or cyclic["v"] != "cycle-v-visible":
        raise AssertionError("循环嵌套原输入引用或普通 v 被改动")
    deepest = deep
    for _ in range(120):
        deepest = deepest["layer"]
    _assert_preserved_raw(deepest["v"], "deep-v-visible", "超深嵌套原输入 v")
    _assert_preserved_raw(deepest["password"], raw_deep, "超深嵌套原输入 password")
