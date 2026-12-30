"""问题 2：关闭偏好缓存一致性（sidecar 失效标记 / TTL / GET 修复）。

壳侧最终执行哪个关闭行为由 Rust 单测（`resolve_close_behavior_order` + 真实临时目录）
验证；本文件验证后端事实来源（DB）、旧文件状态、失效标记协议与 GET 修复，覆盖：

* quit→ask / quit→tray 原子替换失败（旧 sidecar 必须失效，不能只剩旧值）；
* tray→ask 旧文件删除失败（标记兜底拦截旧文件）；
* 失效标记命中旧 sidecar 但 DB 已是新值；
* 缺失 / 损坏 / 过期 / 与 DB 不一致时的 GET 修复；
* 正常有效 sidecar 不重写（GET 不每次落盘）；
* 非法值不覆盖、不失效已有缓存；标记损坏/通配保守失效；
* 失效手段全部失败时如实 error 日志。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import agent.api.server as server_module
from agent.api.server import create_app
from agent.credentials.store import MemoryKeyring


@pytest.fixture()
def ui_client(settings, db_conn):
    app = create_app(settings, db_conn)
    app.state.ctx.credentials._kr = MemoryKeyring()
    with TestClient(app) as c:
        yield c, app


def _side(settings) -> Path:
    return Path(settings.data_dir) / server_module.UI_CLOSE_BEHAVIOR_FILE


def _marker(settings) -> Path:
    return Path(settings.data_dir) / server_module.UI_CLOSE_BEHAVIOR_INVALID_FILE


def _sha(raw: bytes | str) -> str:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    return hashlib.sha256(data).hexdigest()


def _put(client: TestClient, value: str):
    resp = client.put("/api/settings/ui", json={"close_behavior": value})
    assert resp.status_code == 200, resp.text
    assert resp.json()["close_behavior"] == value
    return resp


def _db_close_behavior(app) -> str:
    return app.state.ctx.settings_store.get("ui.close_behavior", "ask")


def _pin_fresh_sidecar(side: Path, *, age_seconds: float = 60.0) -> None:
    """用 os.utime 显式构造确定有效的新鲜 sidecar mtime（TTL 内且严格早于当前时钟）。

    紧贴写入后立即读时，Windows 上 `st_mtime` 与 `time.time()` 的浮点换算可能相差
    1 ULP（约 -2.4e-7s，日志显示 age=-0s），会被“未来时间戳不可信”保护判为无效。
    这不是真实的未来时间；测试只固定“有效缓存”的 mtime，保留真实文件读写、
    原有断言与生产侧的未来时间戳保护。
    """
    stamp = time.time() - age_seconds
    os.utime(side, (stamp, stamp))


def _replace_failure(src, dst):  # noqa: ANN001, ANN202
    raise OSError("simulated os.replace failure")


@pytest.mark.parametrize(
    "new_value",
    ["ask", "tray"],
    ids=["quit-to-ask", "quit-to-tray"],
)
def test_replace_failure_invalidates_old_sidecar_and_get_repairs(
    ui_client, settings, monkeypatch, caplog, new_value
):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "quit").json()["close_behavior"] == "quit"
    assert side.read_text(encoding="utf-8") == "quit"

    with monkeypatch.context() as m:
        m.setattr(server_module.os, "replace", _replace_failure)
        with caplog.at_level(logging.ERROR):
            resp = client.put(
                "/api/settings/ui", json={"close_behavior": new_value}
            )
        # DB 已保存新值；响应形状/状态码不变，仍返回新值、ok 仍为 True。
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True
        assert resp.json()["close_behavior"] == new_value
        assert _db_close_behavior(app) == new_value
        # 旧 sidecar 必须已失效：本场景 unlink 正常，因此旧文件被删除 + 标记保留。
        assert not side.exists(), "替换失败后旧 sidecar 不得继续留在原位被信任"
        assert marker.exists(), "必须写入独立失效标记"
        payload = json.loads(marker.read_text(encoding="utf-8"))
        assert payload["version"] == 1
        assert payload["sha256"] == _sha(b"quit"), "标记记录旧 sidecar 原始字节 sha256"
        assert payload["reason"] == "write_failed"
        assert isinstance(payload["created_at"], int)
        assert server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
        assert list(side.parent.glob("ui-close-behavior.*.tmp")) == []
    messages = [record.getMessage() for record in caplog.records]
    assert any("ui-close-behavior" in msg for msg in messages), messages
    assert any(
        "已保存到 DB" in msg and "ui-close-behavior" in msg for msg in messages
    ), messages
    assert any(record.levelno >= logging.ERROR for record in caplog.records)

    # GET 按 DB 新值修复 sidecar，并清理失效标记。
    repaired = client.get("/api/settings/ui")
    assert repaired.status_code == 200
    assert repaired.json()["close_behavior"] == new_value
    assert side.read_text(encoding="utf-8") == new_value
    assert not marker.exists(), "GET 修复后应清理失效标记"
    _pin_fresh_sidecar(side)
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) == new_value
    )


def test_get_ui_settings_uses_locked_read_db_ensure_helper(
    ui_client, settings, monkeypatch
):
    """GET 必须走“锁内读 DB + ensure”helper（否则未来线程池化会有丢失更新）。"""
    client, app = ui_client
    calls: list[bool] = []
    real = server_module._read_db_close_behavior_and_ensure_sidecar

    def _spy(data_dir, read_db):  # noqa: ANN001, ANN202
        calls.append(True)
        return real(data_dir, read_db)

    with monkeypatch.context() as m:
        m.setattr(server_module, "_read_db_close_behavior_and_ensure_sidecar", _spy)
        resp = client.get("/api/settings/ui")
    assert resp.status_code == 200
    assert calls == [True], "GET /api/settings/ui 必须使用锁内读 DB + ensure 的路径"


def test_concurrent_get_and_put_keep_new_sidecar_over_old_db_read(settings):
    """锁覆盖 GET 的读 DB + ensure：GET 读到旧值期间 PUT 写新值时，sidecar 最终为新值。"""
    data_dir = settings.data_dir
    side = Path(data_dir) / server_module.UI_CLOSE_BEHAVIOR_FILE
    assert server_module._write_ui_close_behavior(data_dir, "quit") is True
    assert side.read_text(encoding="utf-8") == "quit"

    db_state = {"value": "quit"}
    read_started = threading.Event()
    put_attempted = threading.Event()

    def read_db() -> str:
        value = db_state["value"]
        read_started.set()
        # 等测试主线程启动 PUT；PUT 写 sidecar 会尝试同一把 RLock，被当前 GET 挡住。
        put_attempted.wait(5.0)
        time.sleep(0.05)
        return value

    get_result: dict[str, str] = {}

    def run_get() -> None:
        get_result["value"] = (
            server_module._read_db_close_behavior_and_ensure_sidecar(data_dir, read_db)
        )

    get_thread = threading.Thread(target=run_get, daemon=True)
    get_thread.start()
    assert read_started.wait(5.0), "GET 未进入读 DB 临界区"

    put_errors: list[BaseException] = []

    def run_put() -> None:
        try:
            # 模拟 PUT：DB 先提交新值，再写 sidecar（写 sidecar 会等 GET 释放锁）。
            db_state["value"] = "ask"
            server_module._write_ui_close_behavior(data_dir, "ask")
        except BaseException as exc:  # noqa: BLE001
            put_errors.append(exc)

    put_thread = threading.Thread(target=run_put, daemon=True)
    put_thread.start()
    put_attempted.set()
    get_thread.join(5.0)
    put_thread.join(5.0)
    assert not get_thread.is_alive() and not put_thread.is_alive(), "并发线程未结束"
    assert not put_errors, put_errors
    assert get_result.get("value") == "quit", "GET 应读到旧 DB 值（构造丢失更新窗口）"
    # 关键：GET 的 ensure 不得把旧值 quit 写回 PUT 刚写入的新 sidecar ask。
    assert side.read_text(encoding="utf-8") == "ask", (
        "并发 GET/PUT 后 sidecar 被旧 DB 值覆盖，存在丢失更新"
    )
    _pin_fresh_sidecar(side)
    assert server_module._read_valid_close_behavior_sidecar(data_dir) == "ask"


def test_update_entry_invalidates_even_if_writer_reports_failure_without_side_effects(
    ui_client, settings, monkeypatch, caplog
):
    """更新入口必须检查 writer 返回值：即使 writer 只返回 False，也要确保旧缓存失效。"""
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "quit").json()["close_behavior"] == "quit"

    with monkeypatch.context() as m:
        m.setattr(server_module, "_write_ui_close_behavior", lambda data_dir, behavior: False)
        with caplog.at_level(logging.ERROR):
            resp = client.put("/api/settings/ui", json={"close_behavior": "ask"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["close_behavior"] == "ask"
        assert _db_close_behavior(app) == "ask"
        # writer 未做任何失效动作时，更新入口的兜底仍写入精确失效标记并删除旧文件。
        assert not side.exists()
        assert marker.exists()
        payload = json.loads(marker.read_text(encoding="utf-8"))
        assert payload["sha256"] == _sha("quit")
        assert (
            server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
        )
        messages = [record.getMessage() for record in caplog.records]
        assert any("已保存到 DB" in msg for msg in messages), messages


def test_delete_failure_keeps_old_file_but_marker_blocks_it_until_get_repairs(
    ui_client, settings, monkeypatch
):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "tray").json()["close_behavior"] == "tray"
    assert side.read_text(encoding="utf-8") == "tray"

    real_unlink = Path.unlink

    def _unlink(src, *args, **kwargs):  # noqa: ANN001, ANN202
        if Path(src) == side:
            raise OSError("simulated delete failure")
        return real_unlink(src, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(server_module.os, "replace", _replace_failure)
        m.setattr(Path, "unlink", _unlink)
        resp = client.put("/api/settings/ui", json={"close_behavior": "ask"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["close_behavior"] == "ask"
        assert _db_close_behavior(app) == "ask"
        # tray→ask：替换失败且旧文件删除失败 → 旧文件仍是 tray，但标记按旧字节命中。
        assert side.exists(), "删除失败时旧文件残留"
        assert side.read_text(encoding="utf-8") == "tray", "残留旧文件仍是旧值"
        assert marker.exists()
        payload = json.loads(marker.read_text(encoding="utf-8"))
        assert payload["sha256"] == _sha("tray"), "标记按旧 sidecar 原始字节计算"
        assert payload["reason"] == "write_failed"
        assert (
            server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
        ), "标记命中时旧 sidecar 不得被当作有效缓存"
        assert list(side.parent.glob("ui-close-behavior.*.tmp")) == []

    # 旧文件还在也不影响：GET 以 DB=ask 修复并清理标记。
    repaired = client.get("/api/settings/ui")
    assert repaired.json()["close_behavior"] == "ask"
    assert side.read_text(encoding="utf-8") == "ask"
    assert not marker.exists()


def test_marker_hit_old_sidecar_with_new_db_value_get_repairs(
    ui_client, settings, monkeypatch
):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "quit").json()["close_behavior"] == "quit"

    with monkeypatch.context() as m:
        m.setattr(server_module.os, "replace", _replace_failure)
        resp = client.put("/api/settings/ui", json={"close_behavior": "ask"})
        assert resp.status_code == 200
    assert _db_close_behavior(app) == "ask"
    assert marker.exists()
    # 模拟旧 sidecar 仍残留（例如删除也失败）：DB 是新值 ask，旧文件是 quit，标记命中旧值。
    side.write_text("quit", encoding="utf-8")
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    )
    assert client.get("/api/settings/ui").json()["close_behavior"] == "ask"
    assert side.read_text(encoding="utf-8") == "ask"
    assert not marker.exists()


def test_corrupt_wildcard_and_malformed_marker_are_conservatively_invalid(settings):
    side, marker = _side(settings), _marker(settings)
    side.parent.mkdir(parents=True, exist_ok=True)
    side.write_text("quit", encoding="utf-8")
    _pin_fresh_sidecar(side)
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) == "quit"
    )

    marker.write_text(json.dumps({"version": 1, "sha256": "*"}), encoding="utf-8")
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    ), "通配失效必须拦截任何 sidecar"

    marker.write_text("{broken", encoding="utf-8")
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    ), "损坏标记保守视为失效"

    marker.write_text(json.dumps({"version": 1}), encoding="utf-8")
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    ), "缺 sha256 的标记保守视为失效"

    marker.write_text(
        json.dumps({"version": 1, "sha256": "z" * 64}), encoding="utf-8"
    )
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    )

    # 精确命中旧值才失效；内容不同的合法新 sidecar 不受旧标记影响。
    marker.write_text(
        json.dumps({"version": 1, "sha256": _sha("quit")}), encoding="utf-8"
    )
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    )
    side.write_text("tray", encoding="utf-8")
    _pin_fresh_sidecar(side)
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) == "tray"
    )


def test_ttl_expiry_and_future_mtime_are_not_trusted(settings):
    side = _side(settings)
    side.parent.mkdir(parents=True, exist_ok=True)
    side.write_text("quit", encoding="utf-8")
    now = time.time()
    ttl = server_module.UI_CLOSE_BEHAVIOR_TTL_SECONDS
    assert ttl == 7 * 24 * 60 * 60, "TTL 必须与 Rust CLOSE_BEHAVIOR_SIDECAR_TTL 一致"

    recent = now - 6 * 24 * 60 * 60
    os.utime(side, (recent, recent))
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) == "quit"
    ), "TTL 内（6 天）仍有效"
    expired = now - ttl - 60
    os.utime(side, (expired, expired))
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    ), "超过 7 天 TTL 的 sidecar 必须视为无效"
    # 时钟回拨/未来 mtime：无法证明新鲜度，同样无效（不当作永久新鲜）。
    future = now + 3600
    os.utime(side, (future, future))
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    )
    # 注入 now 验证边界：恰好 TTL 有效，多 1 秒过期。
    base = 1_700_000_000.0
    os.utime(side, (base, base))
    assert (
        server_module._read_valid_close_behavior_sidecar(
            settings.data_dir, now=base + ttl
        )
        == "quit"
    )
    assert (
        server_module._read_valid_close_behavior_sidecar(
            settings.data_dir, now=base + ttl + 1
        )
        is None
    )


def test_get_repairs_missing_corrupt_expired_and_mismatched_sidecar(
    ui_client, settings, monkeypatch
):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)

    # 1) 缺失：首次 GET 按 DB 值预热 sidecar（默认 ask）。
    first = client.get("/api/settings/ui")
    assert first.status_code == 200
    assert first.json()["close_behavior"] == "ask"
    assert side.read_text(encoding="utf-8") == "ask"
    assert not marker.exists()

    # 固定为确定有效的新鲜缓存：随后 3 次 GET 必须判定“有效且匹配 DB”而不重写。
    _pin_fresh_sidecar(side)
    # 2) 有效且与 DB 一致：GET 不得重写 sidecar（不每次 GET 都写）。
    calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def _spy(src, dst):  # noqa: ANN001, ANN202
        calls.append((str(src), str(dst)))
        return real_replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(server_module.os, "replace", _spy)
        for _ in range(3):
            assert client.get("/api/settings/ui").json()["close_behavior"] == "ask"
    assert calls == [], f"有效且匹配 DB 的 sidecar 不应被重写：{calls}"

    # 3) 损坏：GET 重写为 DB 值。
    side.write_text("garbage", encoding="utf-8")
    assert client.get("/api/settings/ui").json()["close_behavior"] == "ask"
    assert side.read_text(encoding="utf-8") == "ask"

    # 4) 过期：GET 重写为 DB 值。
    side.write_text("quit", encoding="utf-8")
    old = time.time() - server_module.UI_CLOSE_BEHAVIOR_TTL_SECONDS - 120
    os.utime(side, (old, old))
    assert client.get("/api/settings/ui").json()["close_behavior"] == "ask"
    assert side.read_text(encoding="utf-8") == "ask"

    # 5) 与 DB 不一致：GET 以 DB 为准重写。
    side.write_text("quit", encoding="utf-8")
    _pin_fresh_sidecar(side)
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) == "quit"
    )
    assert client.get("/api/settings/ui").json()["close_behavior"] == "ask"
    assert side.read_text(encoding="utf-8") == "ask"


def test_get_cleans_residual_non_matching_marker_without_rewriting_sidecar(
    ui_client, settings, monkeypatch
):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "quit").json()["close_behavior"] == "quit"
    # 模拟「成功写入新值后删除旧标记失败」：标记记录旧值 tray 的 sha，不命中当前 quit。
    marker.write_text(
        json.dumps(
            {"version": 1, "sha256": _sha("tray"), "created_at": 1, "reason": "write_failed"}
        ),
        encoding="utf-8",
    )
    _pin_fresh_sidecar(side)
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) == "quit"
    )

    calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def _spy(src, dst):  # noqa: ANN001, ANN202
        calls.append((str(src), str(dst)))
        return real_replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(server_module.os, "replace", _spy)
        assert client.get("/api/settings/ui").json()["close_behavior"] == "quit"
    assert calls == [], "只清理残留标记，不重写有效 sidecar"
    assert side.read_text(encoding="utf-8") == "quit"
    assert not marker.exists()


def test_successful_write_clears_invalidation_marker(settings):
    side, marker = _side(settings), _marker(settings)
    side.parent.mkdir(parents=True, exist_ok=True)
    side.write_text("quit", encoding="utf-8")
    marker.write_text(
        json.dumps({"version": 1, "sha256": _sha("quit")}), encoding="utf-8"
    )
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    )
    assert server_module._write_ui_close_behavior(settings.data_dir, "ask") is True
    assert side.read_text(encoding="utf-8") == "ask"
    assert not marker.exists()
    _pin_fresh_sidecar(side)
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) == "ask"
    )


def test_invalid_value_does_not_overwrite_or_invalidate_cache(ui_client, settings):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "tray").json()["close_behavior"] == "tray"
    assert side.read_text(encoding="utf-8") == "tray"
    assert not marker.exists()

    # 直接 writer：非法值不改 sidecar、不写标记、不留 tmp；返回 False。
    assert server_module._write_ui_close_behavior(settings.data_dir, "destroy") is False
    assert side.read_text(encoding="utf-8") == "tray"
    assert not marker.exists()
    assert sorted(p.name for p in side.parent.glob("ui-close-behavior*")) == [
        "ui-close-behavior"
    ]

    # API：非法值 400，也不触碰 sidecar/标记。
    bad = client.put("/api/settings/ui", json={"close_behavior": "explode"})
    assert bad.status_code == 400
    assert side.read_text(encoding="utf-8") == "tray"
    assert not marker.exists()
    assert _db_close_behavior(app) == "tray"


def test_get_repair_failure_keeps_marker_and_returns_db_value(
    ui_client, settings, monkeypatch, caplog
):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "quit").json()["close_behavior"] == "quit"

    real_unlink = Path.unlink

    def _unlink(src, *args, **kwargs):  # noqa: ANN001, ANN202
        if Path(src) == side:
            raise OSError("simulated delete failure")
        return real_unlink(src, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(server_module.os, "replace", _replace_failure)
        m.setattr(Path, "unlink", _unlink)
        with caplog.at_level(logging.ERROR):
            put_resp = client.put(
                "/api/settings/ui", json={"close_behavior": "tray"}
            )
            get_resp = client.get("/api/settings/ui")
        assert put_resp.status_code == 200
        assert put_resp.json()["close_behavior"] == "tray"
        assert get_resp.status_code == 200, "GET 修复失败不得影响设置读取"
        assert get_resp.json()["close_behavior"] == "tray", "GET 仍返回 DB 权威值"
        assert _db_close_behavior(app) == "tray"
    # PUT 与 GET 修复都替换失败且旧文件删不掉：旧文件仍在、标记必须保留（绝不误清）。
    assert side.read_text(encoding="utf-8") == "quit"
    assert marker.exists(), "修复失败时不得清掉失效标记"
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["sha256"] == _sha("quit")
    assert payload["reason"] == "write_failed"
    assert (
        server_module._read_valid_close_behavior_sidecar(settings.data_dir) is None
    )
    messages = [record.getMessage() for record in caplog.records]
    assert any("未能修复 ui-close-behavior" in msg for msg in messages), messages


def test_all_invalidation_mechanisms_failing_logs_error(
    ui_client, settings, monkeypatch, caplog
):
    client, app = ui_client
    side, marker = _side(settings), _marker(settings)
    assert _put(client, "quit").json()["close_behavior"] == "quit"

    real_open = open
    real_unlink = Path.unlink

    def _marker_fails(target, *, reason, log):  # noqa: ANN001, ANN202
        return False

    def _unlink(src, *args, **kwargs):  # noqa: ANN001, ANN202
        if Path(src) == side:
            raise OSError("simulated delete failure")
        return real_unlink(src, *args, **kwargs)

    def _guarded_open(file, *args, **kwargs):  # noqa: ANN001, ANN202
        if Path(file) == side:
            raise OSError("simulated overwrite failure")
        return real_open(file, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(server_module.os, "replace", _replace_failure)
        m.setattr(server_module, "_write_ui_close_behavior_invalidator", _marker_fails)
        m.setattr(Path, "unlink", _unlink)
        m.setattr("builtins.open", _guarded_open)
        with caplog.at_level(logging.ERROR):
            resp = client.put("/api/settings/ui", json={"close_behavior": "ask"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["close_behavior"] == "ask"
        assert _db_close_behavior(app) == "ask"
        assert side.exists()
        assert not marker.exists()
    # 全部失效手段失败：旧值仍可能在（已知最坏情况），但必须如实 error 记录。
    assert side.read_text(encoding="utf-8") == "quit"
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "失效手段全部失败" in msg and "ui-close-behavior" in msg for msg in messages
    ), messages
    assert any(
        "已保存到 DB" in msg and "ui-close-behavior" in msg for msg in messages
    ), messages
    assert any(record.levelno >= logging.ERROR for record in caplog.records)
