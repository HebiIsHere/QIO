"""Backend entrypoint: builds the HTTP + SSE app and serves it.

同一个可执行文件承担两件事，靠命令行参数分流：

* 默认：启动后端服务（uvicorn + 数据库迁移 + 应用维护任务）。
* `--tool-worker`：只执行一个工具请求，然后退出。

分流的**顺序**是这里的关键：worker 分支必须在加载 uvicorn、FastAPI、数据库、
凭据之前返回。所以本模块顶层只 import 标准库，其余全部放进函数 —— 否则
「worker 模式不加载后端服务」这条承诺在冻结产物里就不成立
（`tests/test_entrypoint_split.py` 用真子进程验证这一点）。
"""

from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 只用于标注：运行期不加载
    from fastapi import FastAPI

    from agent.config import Settings

TOOL_WORKER_FLAG = "--tool-worker"
RESET_CREDENTIALS_FLAG = "--reset-credentials"


def is_tool_worker(argv: list[str] | None = None) -> bool:
    """是否进入工具 worker 模式（只有显式传入该参数才算）。"""
    return TOOL_WORKER_FLAG in (argv if argv is not None else sys.argv[1:])


def is_reset_credentials(argv: list[str] | None = None) -> bool:
    """是否进入「重置 QIO」的最小凭据清理模式。"""
    return RESET_CREDENTIALS_FLAG in (argv if argv is not None else sys.argv[1:])


def _run_reset_credentials() -> int:
    """只读取旧数据库的凭据标识并清理系统凭据；不启动任何后端服务。"""
    import json

    from agent.config import Settings
    from agent.services.reset_credentials import purge_credentials_from_db

    result = purge_credentials_from_db(Settings().db_path)
    # 这条输出是**壳与子进程之间的协议**，不是给人看的日志：Windows 上父进程用管道
    # 读取时，子进程 stdout 仍按控制台代码页（cp1252 等）编码，直接写中文会以
    # UnicodeEncodeError 崩掉并留下退出码 1。固定为单行 ASCII JSON（中文转义成
    # \uXXXX），接收端解析后仍是完整中文；成功/业务失败的 0/2 退出码不变。
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result.get("ok") else 2


def create_app() -> "FastAPI":
    """Factory for `uvicorn agent.main:create_app --factory`."""
    from agent.api.server import create_app as build_app
    from agent.config import Settings
    from agent.storage.db import connect
    from agent.storage.migrate import apply_migrations

    settings = Settings()
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    apply_migrations(conn)
    _check_db_identity(settings, conn)
    # 真实进程入口：由 lifespan 在最后一步关闭 DB（测试自己管 fixture 的连接）。
    app = build_app(settings, conn, close_db_on_shutdown=True)
    app.state.settings = settings
    _announce_auth(app.state.auth, settings)
    return app


def _check_db_identity(settings: "Settings", conn) -> None:
    """启动即做一次数据库身份自检：数据目录被外部软件换掉时，日志里要留下证据。

    （界面上的告警走 /api/instance 的 `db` 字段；这里只负责"启动那一刻就记一笔"。）
    """
    from agent.storage.db_identity import (
        check_enabled,
        check_integrity,
        connection_db_path,
    )

    if not check_enabled():
        return
    logger = logging.getLogger("agent.main")
    path = connection_db_path(conn) or str(settings.db_path)
    report = check_integrity(conn, path)
    if report.alert:
        logger.warning("数据库身份异常：%s", report.message)
    else:
        logger.info("数据库身份自检：%s（%s）", report.status, path)


def _announce_auth(auth, settings: "Settings") -> None:
    """把安全模式讲清楚（绝不打印令牌本身）。"""
    logger = logging.getLogger("agent.main")
    if not auth.enabled:
        logger.warning(
            "local API authentication is DISABLED (QIO_DEV_INSECURE=1): "
            "any local process can call the QIO API. Development only."
        )
        return
    if auth.generated:
        where = f"; token written to {settings.session_token_file}" if settings.session_token_file else ""
        logger.warning(
            "no QIO_SESSION_TOKEN configured: generated a per-process session token%s "
            "(set QIO_SESSION_TOKEN, or run the dev script, to connect a frontend)",
            where,
        )


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if is_reset_credentials(args):
        # 分流点：不加载 uvicorn / FastAPI / 数据库迁移 / 正常服务。
        raise SystemExit(_run_reset_credentials())
    if is_tool_worker(args):
        # 分流点：到这里为止没有加载任何后端服务 / 数据库 / 凭据。
        from agent import tool_worker

        raise SystemExit(tool_worker.main(args))

    import uvicorn

    from agent.config import Settings

    settings = Settings()
    # 环境变量（QIO_LOG）可能写成小写：basicConfig 只认大写级别名，非法值会在启动时直接
    # 抛 ValueError（后端根本起不来）。大小写归一，未知值退回 INFO 并在日志里说明。
    _level_raw = str(settings.log_level or "INFO").upper()
    _level = getattr(logging, _level_raw, None)
    if not isinstance(_level, int):
        logging.basicConfig(level=logging.INFO)
        logging.getLogger("agent.main").warning(
            "未知的 QIO_LOG=%r：按 INFO 处理", settings.log_level
        )
    else:
        logging.basicConfig(level=_level)
    app = create_app()
    # R9 契约 §11（W5）：退出收尾（POST /api/lifecycle/shutdown）完成后，由这里让
    # uvicorn **优雅**停下 —— lifespan 的 finally 会再走一次同一个 aclose（幂等），
    # 数据库随后按 close_decision 关闭，进程自己退出。壳按 pid 等它消失，超时才兜底。
    coordinator = getattr(app.state, "shutdown_coordinator", None)

    class _QioServer(uvicorn.Server):
        """收到进程退出信号时先唤醒协调器：结束 SSE 长连接后再优雅关闭。

        否则 uvicorn 的 graceful shutdown 会先等所有连接（包括一直挂着的
        `/api/events` SSE）直到 `timeout_graceful_shutdown`，白等数秒。
        路由退出路径（POST /api/lifecycle/shutdown）已经通过 mark_requested()
        发过信号；这里补齐 Ctrl+C / SIGTERM 等系统信号路径。幂等。
        """

        def handle_exit(self, sig: int, frame: object) -> None:  # type: ignore[override]
            target = getattr(app.state, "shutdown_coordinator", None)
            if target is not None:
                try:
                    target.mark_requested()
                except Exception:  # noqa: BLE001 - 信号路径不能因为通知失败而卡住退出
                    logging.getLogger("agent.main").warning(
                        "shutdown signal notification failed", exc_info=True
                    )
            super().handle_exit(sig, frame)

    server = _QioServer(
        uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            log_level="info",
            # 退出收尾的有界保证：前端可能仍有长连接（SSE /api/events）没关，
            # uvicorn 默认会无限等它们 —— 安装版实测会让后端「aclose 已完成但进程不退」，
            # 壳只能 15s 后强杀。给优雅关闭一个上界，超过就由 uvicorn 取消残留连接。
            timeout_graceful_shutdown=3,
        )
    )
    if coordinator is not None:
        coordinator.set_exit_hook(lambda: setattr(server, "should_exit", True))
    server.run()


if __name__ == "__main__":
    main()
