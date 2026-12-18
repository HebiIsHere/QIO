"""Phase 4A1 修复轮：真实异步后端内容摘要运行时基准（Agent C 草案）。

用途（由 Lead 串行运行，不提交运行产物）：
  cd backend
  uv run --frozen python scripts/phase4a1_version_runtime_bench.py --sizes-mib 8 16 --label baseline
  uv run --frozen python scripts/phase4a1_version_runtime_bench.py --sizes-mib 8 16 --label candidate --output .tmp/phase4a1-fix-bench.json

边界：
* 真实 uvicorn.Server（独立线程/事件循环/真实 HTTP 端口），客户端用 httpx.AsyncClient；
  不启动外部进程、不联网、不加载真实模型；
* 夹具是临时目录里的真实 8 MiB+ 文件（PNG 后缀 + 可复现合成字节，服务器按字节摘要/传输，
  本基准不解码图像；内容是合成数据，不是真实用户语料）；
* 慢摘要只通过受控 hook 在真实摘要边界注入 sleep，最终调用原始 file_identity.content_sha256
  计算真实哈希；不替换结果；hook 记录调用次数/线程/实际 active 峰值；
* 若路由将 content_sha256 改为不经过该绑定的新 helper，digest_calls 会为 0：这是 hook 不命中，
  应把 --extra-hook 指向真实 helper（模块:属性）后再跑，不能把 0 或口径当性能结论；
* 结果只作本机描述性对比（同机先后运行 baseline/candidate），不代替独立验收。
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import random
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import httpx  # noqa: E402


def _png_like(tag: bytes, size: int) -> bytes:
    """可复现的大文件载荷（PNG 魔数开头，其余由固定种子生成）。"""
    rng = random.Random(20261219)
    head = b"\x89PNG\r\n\x1a\n" + tag + size.to_bytes(8, "big")
    body = rng.randbytes(max(0, size - len(head)))
    return head + body


class DigestHook:
    """受控慢摘要边界：真实 hash 前 sleep，统计线程/峰值/次数。"""

    def __init__(self, slow_ms: float) -> None:
        self.slow_s = max(0.0, float(slow_ms)) / 1000.0
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.threads: dict[str, int] = {}
        self.paths: list[str] = []
        self.elapsed_ms: list[float] = []

    def reset(self) -> None:
        with self.lock:
            self.active = 0
            self.max_active = 0
            self.calls = 0
            self.threads = {}
            self.paths = []
            self.elapsed_ms = []

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "digest_calls": self.calls,
                "digest_peak_active": self.max_active,
                "digest_threads": dict(self.threads),
                "digest_elapsed_ms": [round(v, 3) for v in self.elapsed_ms],
                "slow_injected_ms": round(self.slow_s * 1000.0, 1),
            }

    def wrap(self, original):
        def hooked(path, *args, **kwargs):
            started = time.perf_counter()
            with self.lock:
                self.calls += 1
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                name = threading.current_thread().name
                self.threads[name] = self.threads.get(name, 0) + 1
                self.paths.append(os.fspath(path))
            try:
                if self.slow_s > 0:
                    time.sleep(self.slow_s)
                return original(path, *args, **kwargs)
            finally:
                with self.lock:
                    self.active -= 1
                    self.elapsed_ms.append((time.perf_counter() - started) * 1000.0)

        return hooked


async def _wait_health(base: str, timeout: float = 20.0):
    deadline = time.perf_counter() + timeout
    client = httpx.AsyncClient(base_url=base, timeout=4.0)
    try:
        while time.perf_counter() < deadline:
            try:
                resp = await client.get("/api/health")
                if resp.status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.05)
        return False
    finally:
        await client.aclose()


async def _probe_loop(base: str, stop: asyncio.Event, interval: float, samples: list):
    """从客户端反复发轻量 GET /api/health，测慢摘要期间事件循环是否仍推进。"""
    client = httpx.AsyncClient(base_url=base, timeout=30.0)
    try:
        while not stop.is_set():
            t0 = time.perf_counter()
            try:
                resp = await client.get("/api/health")
                samples.append((time.perf_counter() - t0) * 1000.0)
            except httpx.HTTPError:
                samples.append(float("inf"))
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
    finally:
        await client.aclose()


def _summary(samples: list) -> dict:
    finite = sorted(v for v in samples if v != float("inf"))
    if not finite:
        return {"count": len(samples), "failures": len(samples), "max_ms": None, "p95_ms": None}
    p95 = finite[min(len(finite) - 1, int(round(0.95 * (len(finite) - 1))))]
    return {
        "count": len(samples),
        "failures": len(samples) - len(finite),
        "min_ms": round(finite[0], 3),
        "median_ms": round(finite[len(finite) // 2], 3),
        "p95_ms": round(p95, 3),
        "max_ms": round(finite[-1], 3),
    }


async def run_scenario(base: str, att_id: str, size: int, hook: DigestHook, args, scenario: str) -> dict:
    url = f"/api/attachments/{att_id}/content"
    result: dict = {"scenario": scenario, "size_bytes": size, "slow_ms": args.slow_ms}
    samples: list = []
    async with httpx.AsyncClient(base_url=base, timeout=max(120.0, args.slow_ms / 1000.0 * 10 + 30)) as client:
        hook.slow_s = 0.0
        probe_proc = time.perf_counter()
        probe = await client.get(url)
        result["probe_ms"] = round((time.perf_counter() - probe_proc) * 1000.0, 2)
        result["probe_status"] = probe.status_code
        token = probe.headers.get("x-qio-content-version", "")
        result["probe_has_version"] = bool(token)
        # 让启动/lifespan/首次读取的缓存影响不混入受控窗口（进程内同 OS 缓存仍共享）。
        gc.collect()
        hook.reset()
        hook.slow_s = max(0.0, float(args.slow_ms)) / 1000.0
        stop = asyncio.Event()
        prober = asyncio.create_task(_probe_loop(base, stop, args.probe_interval, samples))
        await asyncio.sleep(min(0.15, args.probe_interval * 3))
        t0 = time.perf_counter()
        if scenario == "get-single":
            responses = [await client.get(url)]
        elif scenario == "verify-burst":
            params = {"verify": "1", "expected": token or "stale-token"}
            responses = await asyncio.gather(
                *(client.get(url, params=params) for _ in range(args.concurrency))
            )
        elif scenario == "get-burst":
            responses = await asyncio.gather(
                *(client.get(url) for _ in range(args.concurrency))
            )
        else:
            raise ValueError(f"unknown scenario {scenario}")
        elapsed = (time.perf_counter() - t0) * 1000.0
        await asyncio.sleep(min(0.05, args.probe_interval * 2))
        stop.set()
        await prober
        result["window_ms"] = round(elapsed, 2)
        result["probe_health"] = _summary(samples)
        result.update(hook.snapshot())
        statuses = [r.status_code for r in responses]
        result["status_counts"] = {str(k): statuses.count(k) for k in sorted(set(statuses))}
        result["response_bytes_total"] = sum(len(r.content) for r in responses)
        if scenario == "verify-burst":
            bodies = [r.json() if r.status_code == 200 else {} for r in responses]
            result["verify_unchanged_true"] = sum(1 for b in bodies if b.get("unchanged") is True)
            result["verify_unchanged_false"] = sum(1 for b in bodies if b.get("unchanged") is False)
            result["verify_empty_version"] = sum(1 for b in bodies if b.get("content_version") == "")
            result["verify_with_version"] = sum(1 for b in bodies if b.get("content_version"))
            result["unchanged_claimed_without_version"] = sum(
                1 for b in bodies if b.get("unchanged") is True and not b.get("content_version")
            )
            result["verify_body_contains_raw_image"] = any(
                len(r.content) >= size for r in responses
            )
        else:
            result["get_version_headers"] = sum(1 for r in responses if r.headers.get("x-qio-content-version"))
            result["get_bytes_correct"] = all(
                r.status_code == 200 and len(r.content) == size for r in responses
            )
    return result


def _peak_rss() -> dict:
    try:
        import resource  # type: ignore

        usage = resource.getrusage(resource.RUSAGE_SELF)
        value = int(usage.ru_maxrss)
        return {"ru_maxrss": value, "unit": "bytes" if sys.platform == "win32" else "kib"}
    except Exception:  # noqa: BLE001
        return {}


async def _amain(args) -> dict:
    import uvicorn

    import agent.api.server as server_module
    import agent.services.attachments as attachments_module
    import agent.services.file_identity as file_identity_module
    from agent.api.server import create_app
    from agent.config import Settings
    from agent.credentials.store import MemoryKeyring
    from agent.storage.db import connect
    from agent.storage.migrate import apply_migrations

    hook = DigestHook(args.slow_ms)
    original = file_identity_module.content_sha256
    wrapped = hook.wrap(original)
    targets = [file_identity_module, attachments_module]
    for name in args.extra_hook or []:
        mod_name, _, attr = name.partition(":")
        module = __import__(mod_name, fromlist=[attr])
        if not hasattr(module, attr):
            raise SystemExit(f"--extra-hook 找不到 {name}")
        targets.append(module)
    targets.append(server_module)
    for module in targets:
        if hasattr(module, "content_sha256"):
            setattr(module, "content_sha256", wrapped)

    report: dict = {
        "label": args.label,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "scenarios": [],
        "errors": [],
    }
    with tempfile.TemporaryDirectory(prefix="qio-phase4a1-bench-") as tmp:
        root = Path(tmp)
        data_dir = root / "data"
        (data_dir / "attachments").mkdir(parents=True, exist_ok=True)
        conn = connect(root / "bench.db")
        apply_migrations(conn)
        app = create_app(Settings(data_dir=data_dir, dev_insecure=True), conn)
        ctx = app.state.ctx
        ctx.credentials._kr = MemoryKeyring()
        ctx.attachments.data_dir = data_dir
        fixtures: list[tuple[int, Path, str]] = []
        for index, size_mib in enumerate(args.sizes_mib):
            size = int(round(float(size_mib) * 1024 * 1024))
            if size <= 0:
                raise SystemExit("--sizes-mib 必须为正数（支持小数）")
            path = root / f"bench-{index}-{size}.png"
            path.write_bytes(_png_like(f"bench{index}".encode(), size))
            att = ctx.attachments.register_source(path=str(path), source_kind="desktop_path")
            fixtures.append((size, path, att.id))
        port = 0
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", loop="asyncio")
        server = uvicorn.Server(config)
        server_thread: dict = {}

        def run_server():
            server_thread["ident"] = threading.get_ident()
            server_thread["name"] = threading.current_thread().name
            server.run()

        thread = threading.Thread(target=run_server, name="qio-bench-uvicorn", daemon=True)
        thread.start()
        base = ""
        deadline = time.perf_counter() + 20.0
        while time.perf_counter() < deadline:
            if server.started:
                sock = server.servers[0].sockets[0]
                port = sock.getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                break
            time.sleep(0.02)
        if args.tracemalloc:
            tracemalloc.start()
        try:
            if not base or not await _wait_health(base):
                raise SystemExit("uvicorn 没有就绪")
            report["server"] = {
                "loop_thread_name": server_thread.get("name"),
                "loop_thread_ident": server_thread.get("ident"),
                "lifespan": True,
            }
            for size, path, att_id in fixtures:
                scenarios = args.scenario or ["get-single", "verify-burst", "get-burst"]
                for scenario in scenarios:
                    item = await run_scenario(base, att_id, size, hook, args, scenario)
                    item["release_before_digest"] = True
                    item["digest_on_server_loop_thread"] = hook.threads.get(
                        str(server_thread.get("name")), 0
                    )
                    report["scenarios"].append(item)
                    print(json.dumps(item, ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            server.should_exit = True
            thread.join(timeout=15.0)
            if args.tracemalloc:
                try:
                    current, peak = tracemalloc.get_traced_memory()
                    report["tracemalloc"] = {
                        "current_bytes": current,
                        "peak_bytes": peak,
                    }
                finally:
                    tracemalloc.stop()
            report["peak_rss"] = _peak_rss()
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="QIO Phase 4A1 内容摘要真实异步后端基准（草案）")
    parser.add_argument("--sizes-mib", nargs="+", type=float, default=[8, 16])
    parser.add_argument("--slow-ms", type=float, default=150.0)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--scenario", action="append", choices=["get-single", "verify-burst", "get-burst"])
    parser.add_argument("--probe-interval", type=float, default=0.02)
    parser.add_argument("--extra-hook", action="append", default=[], help="module:attr — 额外真实摘要 helper 入口")
    parser.add_argument("--tracemalloc", action="store_true", help="记录 Python 分配峰值（有额外开销，默认关）")
    parser.add_argument("--label", default="unlabeled")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    report = asyncio.run(_amain(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.output is not None:
        args.output.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
