from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import pytest

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 0. 测试进程内的线程上限 —— 必须最早设置（在任何 numpy / onnxruntime /
#    tokenizers 导入之前）。xdist 下每个 worker 是独立进程，多个 worker 同时加载
#    数值库时，默认每进程开满物理核线程会让整机线程数严重超订，既拖慢总耗时也让
#    时序敏感用例抖动。这里只影响测试进程，不改生产行为（生产不导入本文件）。
#    setdefault：机器上有特殊需要时可用同名环境变量显式覆盖。
# ---------------------------------------------------------------------------
for _thread_env_var in (
    'OMP_NUM_THREADS',
    'OPENBLAS_NUM_THREADS',
    'MKL_NUM_THREADS',
    'NUMEXPR_NUM_THREADS',
    'VECLIB_MAXIMUM_THREADS',
):
    os.environ.setdefault(_thread_env_var, '1')

# 测试环境显式选择「开发豁免」：绝大多数测试关心的是业务行为，不是认证。
# 认证本身由 tests/test_api_auth.py 专门覆盖（那里显式传入会话令牌，
# 并且断言无令牌 401 / 恶意 origin 403）。
os.environ.setdefault('QIO_DEV_INSECURE', '1')
# 数据库身份自检默认关闭：它的基线存在用户级位置（注册表），测试不该碰。
# 需要测自检的用例（tests/test_db_identity.py）自己打开，并把基线指向 tmp_path。
os.environ.setdefault('QIO_DISABLE_DB_CHECK', '1')

# 开发机上的 QIO_DATA_DIR 不得泄漏进测试。它是「整个应用的数据落点覆盖」，
# 而且 agent.config.Settings.__post_init__ 是无条件覆盖 —— 连显式传进来的
# Settings(data_dir=tmp_path) 也会被它改掉。开发机设了 QIO_DATA_DIR 时，
# 用例会真的写到用户数据目录（实测：PermissionError 以及跨用例互相污染）。
# 测试必须自己声明落点：这里直接摘掉它，需要它的用例（如
# tests/test_entrypoint_split.py）自己构造子进程环境显式传。
os.environ.pop('QIO_DATA_DIR', None)

from agent.config import Settings
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

# ---------------------------------------------------------------------------
# 1. 标记（marker）约定
# ---------------------------------------------------------------------------
# real_migrations：该用例必须走真实迁移（逐次对独立空库 apply_migrations），
#   不能用 session/worker 级模板库克隆。用于迁移 / 升级 / 旧版本兼容 / 结构缺失 /
#   损坏自愈 / DB 初始化 / 持久性类用例（判据见 docs/SETUP.md 测试章节）。
REAL_MIGRATIONS_MARKER = 'real_migrations'
# serial：该用例依赖真实进程清理 / 共享系统资源 / 严格时序 / 固定端口，
#   不能与并行组的其它用例同时跑（入口脚本第二阶段 -m serial -p no:xdist）。
SERIAL_MARKER = 'serial'

# 显式串行清单的唯一维护来源：support/serial_registry.py（文件级 / 用例级 + 原因）。
# 这里继续导入为模块属性，保持既有测试中的 conftest.SERIAL_MODULES / SERIAL_NODEIDS 可读。
from support.serial_registry import SERIAL_MODULES, SERIAL_NODEIDS


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):  # noqa: ANN001
    '''把显式串行清单落成 pytest.mark.serial（不改各测试文件本身）。'''
    del config
    for item in items:
        module_name = Path(str(item.fspath)).name
        reason = SERIAL_MODULES.get(module_name)
        if reason is None:
            for prefix, node_reason in SERIAL_NODEIDS.items():
                location, _, rest = item.nodeid.partition('::')
                normalized = Path(location).name + '::' + rest
                if normalized == prefix or normalized.startswith(prefix + '['):
                    reason = node_reason
                    break
        if reason is not None and item.get_closest_marker(SERIAL_MARKER) is None:
            item.add_marker(pytest.mark.serial(reason=reason))


# ---------------------------------------------------------------------------
# 2. 模板数据库：每个 xdist worker 一次（session 级），用当前代码与真实迁移生成
#    空白模板；每个用例仍拿到独立 tmp_path 数据库，用 sqlite3 backup API 复制。
#
#    不变量（刻意保留）：
#    * 模板生成走真实 agent.storage.db.connect + apply_migrations，与生产同路径；
#      迁移/升级/旧版本/损坏自愈等用例由 real_migrations 标记逐次真实迁移
#      （见 db_conn fixture），不依赖模板。
#    * 模板只读（RO 连接）；每次运行重新生成，放 pytest 的 worker 专属 basetemp，
#      不进仓库，也不跨运行复用（避免拿到过期结构）。
#    * 克隆用 sqlite3 backup API（不是文件复制）：模板 WAL 已 checkpoint，
#      backup 取一致快照，不依赖未 checkpoint 的 -wal 文件。
#    * 克隆出独立文件后再用生产 connect() 建连接：foreign_keys=ON / WAL /
#      busy_timeout=5000 与生产完全一致；两个克隆互不影响。
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DbTemplate:
    '''session/worker 级空白模板库。'''

    path: Path
    source: sqlite3.Connection  # 只读模板连接，仅用于 backup()
    schema_version: int
    built_ms: float


def _open_template_readonly(path: Path) -> sqlite3.Connection:
    uri = 'file:' + path.as_posix() + '?mode=ro'
    try:
        return sqlite3.connect(uri, uri=True)
    except sqlite3.OperationalError:
        # 个别平台/SQLite 版本对「WAL 库只读打开」要求 -shm 存在；模板文件在本次
        # 运行内不会再被写入，immutable=1 明确告诉 SQLite 可以免锁只读。
        return sqlite3.connect('file:' + path.as_posix() + '?mode=ro&immutable=1', uri=True)


@pytest.fixture(scope='session')
def db_template(tmp_path_factory: pytest.TempPathFactory) -> DbTemplate:
    '''用当前代码 + 真实迁移生成 worker 专属空白模板（每个 worker 一次）。'''
    # tmp_path_factory 在 xdist 下是 worker 专属 basetemp（pytest-<n>），不与他人共享。
    template_dir = tmp_path_factory.mktemp('qio-db-template')
    template_path = template_dir / 'template.db'
    started = perf_counter()
    writer = connect(template_path)
    try:
        apply_migrations(writer)
        # 把 WAL 内容并回主库：backup API 本就能取一致快照，这里先 checkpoint
        # 让模板文件自洽（即使将来有工具直接读模板文件也不会看到半份 WAL）。
        writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        version_row = writer.execute('SELECT MAX(version) FROM schema_version').fetchone()
    finally:
        writer.close()
    built_ms = (perf_counter() - started) * 1000.0
    DB_TEMPLATE_BUILD_MS.append(built_ms)
    source = _open_template_readonly(template_path)
    template = DbTemplate(
        path=template_path,
        source=source,
        schema_version=int(version_row[0]) if version_row is not None else -1,
        built_ms=built_ms,
    )
    yield template
    source.close()


def clone_template_db(template: DbTemplate, destination: Path) -> sqlite3.Connection:
    '''从只读模板用 sqlite3 backup API 克隆出独立数据库连接。

    返回的连接用生产 connect() 打开：foreign_keys / WAL / busy_timeout 与生产一致。
    '''
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(str(destination))
    try:
        # 目标库是测试用的一次性副本：backup 期间不需要每次页写都 fsync。
        # 复制完成后由 connect() 打开，之后的写入仍按生产的默认同步级别进行。
        raw.execute('PRAGMA synchronous=OFF')
        template.source.backup(raw)
    finally:
        raw.close()
    return connect(destination)


def build_real_migration_connection(target: Path) -> sqlite3.Connection:
    '''真实迁移路径：对独立空库逐次 apply_migrations（迁移/升级/自愈类用例）。

    单独抽成函数是为了让 tests/test_test_infra_*.py 能用 spy 计数验证
    「real_migrations 用例确实调用了迁移」，而不是看模板是否长得对。
    '''
    conn = connect(target)
    apply_migrations(conn)
    return conn


def _wants_real_migrations(request: pytest.FixtureRequest) -> bool:
    '''real_migrations 标记 + QIO_TEST_REAL_MIGRATIONS 环境变量都可强制真实迁移。'''
    forced = os.environ.get('QIO_TEST_REAL_MIGRATIONS', '').strip().lower()
    if forced in ('1', 'true', 'yes', 'on'):
        return True
    return request.node.get_closest_marker(REAL_MIGRATIONS_MARKER) is not None


# 基础设施自测用：记录每个 db_conn 实际走的路径（模板克隆 / 真实迁移）。
# 只在测试进程内存在，不影响生产，也不参与任何断言以外的逻辑。
DB_CONN_EVENTS: list[dict[str, object]] = []
# 每个 worker 的模板构建耗时（毫秒，实测；由 run_backend_suite 的插件读取统计）。
DB_TEMPLATE_BUILD_MS: list[float] = []
# app_ctx / db_conn 收尾无法确认后台执行单元结束时，这里保留强引用且不关闭连接：
# 线程/协程仍可能使用它，盲目 close 会导致 SQLite C 层 use-after-free（进程崩溃）。
# 每个测试的库都在自己的 tmp_path，不跨用例共享；仅失败收尾路径会保留到进程结束。
_KEEP_OPEN_DB_CONNS: dict[int, object] = {}


class AppContextCleanupError(RuntimeError):
    '''app_ctx / db_conn 收尾出现真实故障（aclose 抛错 / 报告无法判定 / 重活等待失败）。

    这类故障与「关闭报告未确认干净」不同：收尾本身没能跑完，必须以 teardown
    error 如实暴露；同时数据库连接保持打开（可能仍有线程/协程在用）。
    '''


def _keep_db_connection_open(conn: object, reason: str) -> None:
    _KEEP_OPEN_DB_CONNS[id(conn)] = conn
    logger.warning('数据库连接保持打开（%s），未确认后台结束；不关闭以免 use-after-free', reason)


def _release_db_connection(conn: sqlite3.Connection, *, surface_errors: bool = False) -> bool:
    '''等待重活线程结束后关闭连接；任何无法确认安全的情况都保持连接打开。'''
    try:
        from agent.services.heavy import wait_for_heavy_work

        asyncio.run(wait_for_heavy_work(timeout=30.0))
    except Exception as exc:  # noqa: BLE001 - 收尾等待失败不能吞掉测试结果，但绝不盲目关连接
        logger.warning('heavy work drain before db close failed', exc_info=True)
        _keep_db_connection_open(conn, 'heavy work drain failed')
        if surface_errors:
            raise AppContextCleanupError(
                'heavy work did not confirm idle before db close; db connection kept open'
            ) from exc
        return False
    if id(conn) in _KEEP_OPEN_DB_CONNS:
        # app_ctx.aclose() 没有确认所有后台执行单元结束：连接同样必须保持打开。
        return False
    conn.close()
    return True


def _evaluate_close_report(report: object, conn: object, *, surface_errors: bool) -> bool:
    '''按生产 close_decision 判定能否释放连接；无法判定时保留连接不关闭。'''
    try:
        from agent.services.lifecycle import close_decision

        decision = close_decision(report)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001 - 报告无法判定同样按不安全处理
        logger.warning('app_ctx close report could not be evaluated', exc_info=True)
        _keep_db_connection_open(conn, 'app_ctx close report failed')
        if surface_errors:
            raise AppContextCleanupError(
                'app_ctx close report could not be evaluated; db connection kept open'
            ) from exc
        return False
    if not decision.close_database:
        logger.warning(
            'app_ctx close did not confirm background work finished (%s); keeping db connection open',
            getattr(report, 'detail', ''),
        )
        _keep_db_connection_open(conn, 'app_ctx close not clean')
        return False
    return True


async def _close_app_context_async(
    ctx: object, conn: sqlite3.Connection, *, surface_errors: bool = True
) -> bool:
    '''在当前事件循环里执行生产 AppContext.aclose() 并判定连接能否释放。

    app_ctx 夹具本身是 async，所以 aclose 跑在测试自己（pytest-asyncio 函数级
    runner）的事件循环里：后台任务/锁/事件都归这个 loop 所有，不会出现「在新
    loop 里等旧 loop 的 Task」或旧 loop 关闭后的回调报错。aclose 抛错或报告
    无法判定时保留连接；surface_errors=True 时再抛出 AppContextCleanupError
    （成为真实 teardown error，不覆盖原测试失败——pytest 会同时报告两者）。
    '''
    try:
        report = await ctx.aclose()  # type: ignore[union-attr]
    except Exception as exc:  # noqa: BLE001 - 清理失败留证据，不能据此关闭可能仍在用的连接
        logger.warning('app_ctx.aclose failed; keeping db connection open', exc_info=True)
        _keep_db_connection_open(conn, 'app_ctx aclose failed')
        if surface_errors:
            raise AppContextCleanupError(
                'app_ctx.aclose() failed during teardown; db connection kept open'
            ) from exc
        return False
    except BaseException:
        # 取消/键盘中断等不能让连接在收尾状态未知时被后续关闭。
        logger.warning('app_ctx.aclose interrupted; keeping db connection open', exc_info=True)
        _keep_db_connection_open(conn, 'app_ctx aclose interrupted')
        raise
    return _evaluate_close_report(report, conn, surface_errors=surface_errors)


def _close_app_context(ctx: object, conn: sqlite3.Connection) -> bool:
    '''同步兼容入口（既有基础设施自测/辅助调用）：返回是否可释放连接。

    测试夹具不再走这里——app_ctx 是 async 夹具，直接 await
    _close_app_context_async，把收尾放在拥有这些异步资源的测试 loop 里。
    '''
    return asyncio.run(_close_app_context_async(ctx, conn, surface_errors=False))


@pytest.fixture()
def db_conn_events() -> list[dict[str, object]]:
    '''给 tests/test_test_infra_*.py 观察 db_conn 实际模式的事件列表。'''
    return DB_CONN_EVENTS


@pytest.fixture()
def db_conn(tmp_path: Path, request: pytest.FixtureRequest, db_template: DbTemplate):
    target = tmp_path / 'test.db'
    started = perf_counter()
    if _wants_real_migrations(request):
        # 迁移/升级/旧版本/结构缺失/自愈/初始化/持久性用例：逐次对独立空库
        # 真实重放迁移，不看模板。改名/改造这条分支要同步 real_migrations 清单。
        conn = build_real_migration_connection(target)
        mode = 'real_migrations'
    else:
        conn = clone_template_db(db_template, target)
        mode = 'template_clone'
    duration_ms = (perf_counter() - started) * 1000.0
    DB_CONN_EVENTS.append(
        {
            'nodeid': request.node.nodeid,
            'mode': mode,
            'path': str(target),
            'template': str(db_template.path),
            'duration_ms': duration_ms,
        }
    )
    yield conn
    # 阶段四 CI 崩溃收口：heavy 线程里可能仍有正在执行的任务（装配/预测提交会读写
    # 同一个共享 SQLite 连接）。关闭连接前先等工作线程真正结束，否则 CPython sqlite3
    # C 层会在「连接已关闭、线程仍使用」时崩溃（Windows access violation / Linux SIGSEGV）。
    _release_db_connection(conn, surface_errors=True)


@pytest.fixture()
def app_ctx_data_dir(tmp_path: Path) -> Path:
    '''app_ctx 的数据目录语义：默认 tmp_path（绝大多数既有 ctx fixture 如此）。

    需要 tmp_path/'data' 的用例可覆盖本 fixture，而不必复制整套数据库/应用夹具：

        @pytest.fixture()
        def app_ctx_data_dir(tmp_path):
            return tmp_path / "data"
    '''
    return tmp_path


@pytest.fixture()
async def app_ctx(db_conn, app_ctx_data_dir: Path):
    '''函数级统一 AppContext：复用 db_conn（模板克隆/真实迁移），独立 EventBus 与 MemoryKeyring。

    用 async 夹具是为了让收尾与测试运行在同一个 pytest-asyncio 事件循环里
    （同步用例同样可用：由 pytest-asyncio 的函数级 runner 驱动该夹具；见
    pyproject.toml 的 asyncio_mode = "auto"）。清理顺序：先 await 生产
    AppContext.aclose()（停后台/维护/turn/任务/重活线程/阻塞执行器），只有
    确认干净才允许后续 db_conn teardown 关闭连接；未确认时保留连接不关闭；
    收尾自身抛错时保留连接并抛出真实 teardown error（pytest 同时保留原测试失败）。
    '''
    ctx = _build_app_context(db_conn, app_ctx_data_dir)
    try:
        yield ctx
    finally:
        await _close_app_context_async(ctx, db_conn, surface_errors=True)


def _build_app_context(db_conn, app_ctx_data_dir: Path):
    '''构造函数级 AppContext（夹具与收尾自测共用；不在收尾路径里重复造轮子）。'''
    from agent.api.bus import EventBus
    from agent.credentials.store import MemoryKeyring
    from agent.services.app import AppContext

    ctx = AppContext(Settings(data_dir=app_ctx_data_dir), db_conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


# 下面保留原有 fixtures（no_real_model_calls / fake_verify / settings）不变。
@pytest.fixture(autouse=True)
def no_real_model_calls(request, monkeypatch):
    '''把「验证模型」换成假的，默认成功。

    保存凭据现在会自动做一次真实验证；项目规则明确要求测试不得依赖真实 Key 或
    联网（AGENTS.md）。这里兜住默认路径，具体用例想控制结果时用 fake_verify
    （可抛错、可返回失败分类、可断言「只打了一次、只打了这个地址」）。
    标了 @pytest.mark.real_verify 的用例例外：它们直接测验证逻辑本身
    （网络仍然由 fake 客户端顶替）。
    '''
    if request.node.get_closest_marker('real_verify'):
        yield
        return
    from agent.services import verify as verify_service

    async def _ok(**kwargs):  # noqa: ANN003
        return verify_service.VerifyResult(True, mode='native', detail='fake provider: ok')

    monkeypatch.setattr(verify_service, 'verify_model', _ok)
    monkeypatch.setattr(verify_service, 'list_models', lambda **kwargs: _empty_models())
    yield


async def _empty_models() -> list[str]:
    return []


@pytest.fixture()
def fake_verify(monkeypatch):
    '''可编程的验证桩：fake_verify.set(result) / fake_verify.set_error(exc)。'''
    from agent.services import verify as verify_service

    calls: list[dict] = []

    class _Stub:
        result = verify_service.VerifyResult(True, mode='native', detail='fake provider: ok')
        error: BaseException | None = None

        def set(self, result) -> None:  # noqa: ANN001
            self.result = result

        def set_error(self, exc: BaseException) -> None:
            self.error = exc

        @property
        def calls(self) -> list[dict]:
            return calls

    stub = _Stub()

    async def _verify(**kwargs):  # noqa: ANN003
        calls.append(kwargs)
        if stub.error is not None:
            raise stub.error
        return stub.result

    monkeypatch.setattr(verify_service, 'verify_model', _verify)
    return stub


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / 'data')

# ---------------------------------------------------------------------------
# 3. 旧测试兼容：话题申请是本轮新增的交互，旧测试里的脚本模型可能在真实轮里
#    直接调用 create_topic / switch_topic（它们当时期望工具立即执行）。
#    这些测试不关心「等待用户选择」这一步，因此默认把 topic_* 申请视为用户同意，
#    保持它们原有的「工具照常执行」语义；明确验证申请交互的文件用
#    @pytest.mark.topic_application 关闭这个兜底，走真实审批等待。
#
#    只兜底 bridge 的两种 kind（topic_switch / topic_create）；工具内部的
#    相似冲突二次审批（kind=create_topic）仍保持真实人工审批语义。
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _legacy_tests_auto_approve_topic_applications(request, monkeypatch):
    if request.node.get_closest_marker('topic_application') is not None:
        yield
        return

    from agent.tools import approval as approval_module

    original = approval_module.ApprovalService.request

    async def _request(self, kind, payload, *, turn_id=None, session_id=None):  # noqa: ANN001
        if str(kind or '') in ('topic_switch', 'topic_create'):
            return approval_module.ApprovalResult(
                approval_id='appr_test_auto_topic',
                decision='approved',
            )
        return await original(
            self, kind, payload, turn_id=turn_id, session_id=session_id
        )

    monkeypatch.setattr(approval_module.ApprovalService, 'request', _request)
    yield
